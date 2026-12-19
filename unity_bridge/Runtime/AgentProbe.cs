// AgentProbe: runs inside the built player when started with -agentprobe <dir>.
// A simple bot places towers near the path, the game runs at high speed,
// screenshots are taken at given game times, and a state.json report is written.
using System;
using System.Collections;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Text;
using UnityEngine;

public class AgentProbe : MonoBehaviour
{
    static string Arg(string name, string def = null)
    {
        var a = Environment.GetCommandLineArgs();
        for (int i = 0; i < a.Length - 1; i++) if (a[i] == name) return a[i + 1];
        return def;
    }

    [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.AfterSceneLoad)]
    static void Boot()
    {
        if (Arg("-agentprobe") == null) return;
        var go = new GameObject("AgentProbe");
        DontDestroyOnLoad(go);
        go.AddComponent<AgentProbe>();
    }

    string dir;
    float timeScale, maxTime;
    float botSkill = 1f;   // share of its gold the bot spends on towers: 1 = everything, 0.5 = half (a weaker player)
    int botSpent;
    bool bot;
    List<float> shotTimes;
    readonly List<string> errors = new List<string>();
    readonly List<string> events = new List<string>();
    readonly List<string> shots = new List<string>();
    readonly HashSet<Enemy> seen = new HashSet<Enemy>();
    readonly Dictionary<string, int> spawnedByType = new Dictionary<string, int>();
    int kills, placed, leaked;
    string outcome = "timeout";
    float realStart;

    WaveSpawner spawner;
    TowerPlacer placer;
    FieldInfo fTowers, fSelected, fGridSize;
    MethodInfo mPlace;
    List<Vector2Int> cells = new List<Vector2Int>();
    int nextType;

    void Awake()
    {
        dir = Arg("-agentprobe");
        Directory.CreateDirectory(dir);
        var inv = System.Globalization.CultureInfo.InvariantCulture;
        timeScale = float.Parse(Arg("-probe-timescale", "6"), inv);
        maxTime = float.Parse(Arg("-probe-maxtime", "600"), inv);
        bot = Arg("-probe-bot", "on") == "on";
        botSkill = Mathf.Clamp(float.Parse(Arg("-probe-bot-skill", "1"), inv), 0.1f, 1f);
        shotTimes = Arg("-probe-shots", "20,90").Split(',').Where(s => s.Trim().Length > 0).Select(s => float.Parse(s, inv)).OrderBy(x => x).ToList();
        Application.logMessageReceived += (msg, stack, type) =>
        {
            if ((type == LogType.Error || type == LogType.Exception || type == LogType.Assert) && errors.Count < 30)
                errors.Add(type + ": " + msg + (type == LogType.Exception ? " @ " + stack.Split('\n').FirstOrDefault() : ""));
        };
        // Clean test settings for this run only (not saved to PlayerPrefs).
        Cheats.EnemiesImmortal = Cheats.EnemiesFrozen = Cheats.FreeTowers = Cheats.InfiniteLives = Cheats.ManualWaves = false;
        Cheats.EnemyHealth = Cheats.EnemySpeed = Cheats.TowerDamage = Cheats.TowerFireRate = Cheats.TowerRange = 1f;
        realStart = Time.realtimeSinceStartup;
    }

    IEnumerator Start()
    {
        yield return null;
        spawner = FindAnyObjectByType<WaveSpawner>();
        placer = FindAnyObjectByType<TowerPlacer>();
        if (spawner == null || placer == null) { errors.Add("probe: WaveSpawner/TowerPlacer not found"); outcome = "broken_scene"; yield return Finish(); yield break; }
        var bf = BindingFlags.NonPublic | BindingFlags.Instance;
        fTowers = typeof(TowerPlacer).GetField("towers", bf);
        fSelected = typeof(TowerPlacer).GetField("selected", bf);
        fGridSize = typeof(TowerPlacer).GetField("gridSize", bf);
        mPlace = typeof(TowerPlacer).GetMethod("Place", bf);
        spawner.OnWaveStarted += w => events.Add($"t={Time.time:0} wave {w} started, lives {spawner.Lives}, gold {placer.Gold}");
        spawner.OnLivesChanged += l => leaked++;
        spawner.OnVictory += () => outcome = "victory";
        spawner.OnGameOver += () => outcome = "defeat";
        PrepareCells();
        StartCoroutine(Shots());
        while (outcome == "timeout" && Time.time < maxTime)
        {
            Time.timeScale = timeScale;
            TrackEnemies();
            if (bot) BotStep();
            if (spawner.IsWaiting && spawner.CurrentWave > 0) spawner.StartNextWave(); // skip the pause between waves
            yield return new WaitForSeconds(0.5f);
        }
        if (outcome != "timeout") events.Add($"t={Time.time:0} {outcome}, lives {spawner.Lives}");
        yield return Finish();
    }

    void PrepareCells()
    {
        var path = FindAnyObjectByType<EnemyPath>();
        var size = (Vector2Int)fGridSize.GetValue(placer);
        var all = new List<Vector2Int>();
        for (int x = 0; x < size.x; x++) for (int y = 0; y < size.y; y++) all.Add(new Vector2Int(x, y));
        cells = all.OrderBy(c => DistToPath(placer.CellCenter(c), path)).ToList();
    }

    static float DistToPath(Vector3 p, EnemyPath path)
    {
        float best = float.MaxValue;
        for (int i = 1; i < path.Count; i++)
        {
            Vector3 a = path.GetPoint(i - 1), b = path.GetPoint(i);
            var ab = b - a; ab.y = 0; var ap = p - a; ap.y = 0;
            float t = Mathf.Clamp01(Vector3.Dot(ap, ab) / Mathf.Max(ab.sqrMagnitude, 0.001f));
            best = Mathf.Min(best, (ap - ab * t).magnitude);
        }
        return best;
    }

    // Bot: cycle through LV1 towers, put each on the free cell closest to the path.
    void BotStep()
    {
        var list = (System.Collections.IList)fTowers.GetValue(placer);
        var lv1 = new List<int>();
        for (int i = 0; i < list.Count; i++)
        {
            var name = (string)list[i].GetType().GetField("name").GetValue(list[i]);
            if (name == null || !name.Contains("LV2")) lv1.Add(i);
        }
        if (lv1.Count == 0) return;
        int idx = lv1[nextType % lv1.Count];
        int cost = placer.Cost(idx);
        if (placer.Gold < cost || botSpent + cost > botSkill * (placer.Gold + botSpent)) return;
        fSelected.SetValue(placer, idx);
        foreach (var c in cells)
        {
            if (!placer.CanBuild(c, out _)) continue;
            mPlace.Invoke(placer, new object[] { c });
            placed++; nextType++; botSpent += cost;
            events.Add($"t={Time.time:0} bot placed tower #{idx} at {c}, gold left {placer.Gold}");
            break;
        }
        fSelected.SetValue(placer, -1);
    }

    void TrackEnemies()
    {
        foreach (var e in Enemy.All.ToList())
            if (e != null && seen.Add(e))
            {
                var n = e.name.Replace("(Clone)", "").Trim();
                spawnedByType[n] = spawnedByType.TryGetValue(n, out var k) ? k + 1 : 1;
                e.Died += _ => kills++;
            }
    }

    IEnumerator Shots()
    {
        foreach (var t in shotTimes)
        {
            while (Time.time < t && outcome == "timeout") yield return null;
            if (outcome != "timeout") yield break;
            yield return Shot($"t{t:0}");
        }
    }

    IEnumerator Shot(string name)
    {
        yield return new WaitForEndOfFrame();
        var tex = ScreenCapture.CaptureScreenshotAsTexture();
        var path = Path.Combine(dir, name + ".png");
        File.WriteAllBytes(path, tex.EncodeToPNG());
        Destroy(tex);
        shots.Add(path);
    }

    IEnumerator Finish()
    {
        yield return Shot("final");
        string Q(string s) => "\"" + (s ?? "").Replace("\\", "\\\\").Replace("\"", "\\\"").Replace("\n", " ") + "\"";
        var sb = new StringBuilder("{");
        sb.Append("\"outcome\":").Append(Q(outcome));
        sb.Append(",\"game_time\":").Append(((int)Time.time).ToString());
        sb.Append(",\"real_seconds\":").Append(((int)(Time.realtimeSinceStartup - realStart)).ToString());
        if (spawner != null)
        {
            sb.Append(",\"wave_reached\":").Append(spawner.CurrentWave).Append(",\"wave_count\":").Append(spawner.WaveCount);
            sb.Append(",\"lives_left\":").Append(spawner.Lives);
        }
        if (placer != null) sb.Append(",\"gold_left\":").Append(placer.Gold);
        sb.Append(",\"bot_skill\":").Append(bot ? botSkill.ToString("0.##", System.Globalization.CultureInfo.InvariantCulture) : "null");
        sb.Append(",\"towers_placed_by_bot\":").Append(placed).Append(",\"kills\":").Append(kills).Append(",\"leaks\":").Append(leaked);
        sb.Append(",\"spawned\":{").Append(string.Join(",", spawnedByType.Select(kv => Q(kv.Key) + ":" + kv.Value))).Append('}');
        sb.Append(",\"errors\":[").Append(string.Join(",", errors.Select(Q))).Append(']');
        sb.Append(",\"events\":[").Append(string.Join(",", events.Select(Q))).Append(']');
        sb.Append(",\"screenshots\":[").Append(string.Join(",", shots.Select(Q))).Append("]}");
        File.WriteAllText(Path.Combine(dir, "state.json"), sb.ToString());
        Application.Quit();
    }
}
