// AgentBridge: batchmode entry points used by the Python MCP server.
// Called as: Unity -batchmode -quit -projectPath P -executeMethod AgentBridge.<Method> -bridgeArgs <json file>
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;
using UnityEditor;
using UnityEditor.Build.Reporting;
using UnityEditor.SceneManagement;
using UnityEngine;

public static partial class AgentBridge
{
    const string MainScene = "Assets/Scenes/TowerPlacement.unity";
    const string GeneratedDir = "Assets/Art/Generated";

    static void EnsureFolder(string folder)
    {
        if (string.IsNullOrEmpty(folder) || AssetDatabase.IsValidFolder(folder)) return;
        var parent = Path.GetDirectoryName(folder).Replace('\\', '/');
        EnsureFolder(parent);
        AssetDatabase.CreateFolder(parent, Path.GetFileName(folder));
    }

    // ---------- args ----------
    static string Arg(string name, string def = null)
    {
        var a = Environment.GetCommandLineArgs();
        for (int i = 0; i < a.Length - 1; i++) if (a[i] == name) return a[i + 1];
        return def;
    }

    static void Finish(string outPath, string json, int code)
    {
        if (!string.IsNullOrEmpty(outPath)) File.WriteAllText(outPath, json);
        Debug.Log("[AgentBridge] done code=" + code);
        EditorApplication.Exit(code);
    }

    // ---------- JSON helpers (no deps) ----------
    static string Q(string s) => s == null ? "null" : "\"" + s.Replace("\\", "\\\\").Replace("\"", "\\\"").Replace("\n", "\\n").Replace("\r", "") + "\"";
    static string F(float f) => f.ToString("0.####", System.Globalization.CultureInfo.InvariantCulture);

    // Serialize a SerializedObject's visible properties as JSON (depth-limited).
    static string PropJson(SerializedProperty p, int depth)
    {
        switch (p.propertyType)
        {
            case SerializedPropertyType.Integer: return p.longValue.ToString();
            case SerializedPropertyType.Boolean: return p.boolValue ? "true" : "false";
            case SerializedPropertyType.Float: return F(p.floatValue);
            case SerializedPropertyType.String: return Q(p.stringValue);
            case SerializedPropertyType.Enum: return Q(p.enumValueIndex >= 0 && p.enumValueIndex < p.enumNames.Length ? p.enumNames[p.enumValueIndex] : p.enumValueIndex.ToString());
            case SerializedPropertyType.Color: { var c = p.colorValue; return $"[{F(c.r)},{F(c.g)},{F(c.b)},{F(c.a)}]"; }
            case SerializedPropertyType.Vector2: return $"[{F(p.vector2Value.x)},{F(p.vector2Value.y)}]";
            case SerializedPropertyType.Vector3: return $"[{F(p.vector3Value.x)},{F(p.vector3Value.y)},{F(p.vector3Value.z)}]";
            case SerializedPropertyType.Vector2Int: return $"[{p.vector2IntValue.x},{p.vector2IntValue.y}]";
            case SerializedPropertyType.ObjectReference:
            {
                var o = p.objectReferenceValue;
                if (o == null) return "null";
                var path = AssetDatabase.GetAssetPath(o);
                return Q(string.IsNullOrEmpty(path) ? "scene:" + o.name : path);
            }
        }
        if (depth > 6) return Q("…");
        if (p.isArray && p.propertyType == SerializedPropertyType.Generic)
        {
            var sb = new StringBuilder("[");
            for (int i = 0; i < p.arraySize; i++)
            {
                if (i > 0) sb.Append(',');
                sb.Append(PropJson(p.GetArrayElementAtIndex(i), depth + 1));
            }
            return sb.Append(']').ToString();
        }
        if (p.hasVisibleChildren)
        {
            var sb = new StringBuilder("{");
            var it = p.Copy(); var end = p.GetEndProperty(); bool first = true;
            if (it.NextVisible(true))
                do
                {
                    if (SerializedProperty.EqualContents(it, end)) break;
                    if (!first) sb.Append(','); first = false;
                    sb.Append(Q(it.name)).Append(':').Append(PropJson(it.Copy(), depth + 1));
                } while (it.NextVisible(false));
            return sb.Append('}').ToString();
        }
        return Q(p.propertyType.ToString());
    }

    static string ComponentJson(Component c)
    {
        var so = new SerializedObject(c);
        var it = so.GetIterator(); var sb = new StringBuilder("{"); bool first = true;
        if (it.NextVisible(true))
            do
            {
                if (it.name == "m_Script") continue;
                if (!first) sb.Append(','); first = false;
                sb.Append(Q(it.name)).Append(':').Append(PropJson(it.Copy(), 0));
            } while (it.NextVisible(false));
        return sb.Append('}').ToString();
    }

    // ---------- Dump: game data the agents care about ----------
    public static void Dump()
    {
        string outPath = Arg("-bridgeOut");
        try
        {
            EditorSceneManager.OpenScene(MainScene);
            var sb = new StringBuilder("{");
            sb.Append("\"scene\":").Append(Q(MainScene));
            foreach (var typeName in new[] { "TowerPlacer", "WaveSpawner" })
            {
                var t = TypeByName(typeName);
                var c = t == null ? null : UnityEngine.Object.FindAnyObjectByType(t) as Component;
                sb.Append(",").Append(Q(typeName)).Append(':').Append(c == null ? "null" : ComponentJson(c));
            }
            sb.Append(",\"prefabs\":{");
            bool first = true;
            var usedMats = new HashSet<string>();
            foreach (var guid in AssetDatabase.FindAssets("t:Prefab", new[] { "Assets/Prefabs", "Assets/BugPack" }))
            {
                var path = AssetDatabase.GUIDToAssetPath(guid);
                var go = AssetDatabase.LoadAssetAtPath<GameObject>(path);
                if (go == null) continue;
                var comps = go.GetComponentsInChildren<MonoBehaviour>(true)
                    .Where(m => m != null && (m.GetType().Name == "Tower" || m.GetType().Name == "Enemy")).ToList();
                if (comps.Count == 0) continue;
                if (!first) sb.Append(','); first = false;
                sb.Append(Q(path)).Append(":{");
                for (int i = 0; i < comps.Count; i++)
                {
                    if (i > 0) sb.Append(',');
                    sb.Append(Q(comps[i].GetType().Name)).Append(':').Append(ComponentJson(comps[i]));
                }
                // renderers (child object name, type, materials): what the artist/coder can re-skin
                sb.Append(",\"renderers\":[");
                var rs = go.GetComponentsInChildren<Renderer>(true).Where(r => !(r is ParticleSystemRenderer)).ToList();
                for (int i = 0; i < rs.Count; i++)
                {
                    if (i > 0) sb.Append(',');
                    var mesh = rs[i] is SkinnedMeshRenderer smr ? smr.sharedMesh : rs[i].GetComponent<MeshFilter>()?.sharedMesh;
                    sb.Append("{\"object\":").Append(Q(rs[i].gameObject.name)).Append(",\"type\":").Append(Q(rs[i].GetType().Name))
                      .Append(",\"enabled\":").Append(rs[i].enabled && rs[i].gameObject.activeSelf ? "true" : "false")
                      .Append(",\"mesh\":").Append(Q(mesh == null ? null : AssetDatabase.GetAssetPath(mesh)))
                      .Append(",\"triangles\":").Append(mesh == null ? 0 : (int)(mesh.triangles.Length / 3))
                      .Append(",\"materials\":[").Append(string.Join(",", rs[i].sharedMaterials.Select(m => Q(m == null ? null : AssetDatabase.GetAssetPath(m))))).Append("]}");
                    foreach (var m in rs[i].sharedMaterials) if (m != null) usedMats.Add(AssetDatabase.GetAssetPath(m));
                }
                sb.Append("]}");
            }
            sb.Append("}");
            // materials used by prefabs + everything under Assets/Art/Generated (the artist agent's output)
            // all tower/enemy materials too: an original that is no longer used must still be visible (unchanged?)
            foreach (var guid in AssetDatabase.FindAssets("t:Material", new[] { "Assets/BugPack" }))
                usedMats.Add(AssetDatabase.GUIDToAssetPath(guid));
            bool hasArt = AssetDatabase.IsValidFolder(GeneratedDir);
            if (hasArt) foreach (var guid in AssetDatabase.FindAssets("t:Material", new[] { GeneratedDir }))
                usedMats.Add(AssetDatabase.GUIDToAssetPath(guid));
            sb.Append(",\"materials\":{");
            first = true;
            foreach (var mp in usedMats.Where(x => x.EndsWith(".mat")).OrderBy(x => x))
            {
                var m = AssetDatabase.LoadAssetAtPath<Material>(mp);
                if (m == null) continue;
                if (!first) sb.Append(','); first = false;
                sb.Append(Q(mp)).Append(":{\"shader\":").Append(Q(m.shader != null ? m.shader.name : null));
                foreach (var prop in new[] { "_BaseMap", "_MainTex", "_EmissionMap" })
                    if (m.HasProperty(prop)) sb.Append(",").Append(Q(prop)).Append(':').Append(Q(m.GetTexture(prop) == null ? null : AssetDatabase.GetAssetPath(m.GetTexture(prop))));
                sb.Append(",\"emission_on\":").Append(m.IsKeywordEnabled("_EMISSION") ? "true" : "false");
                foreach (var prop in new[] { "_BaseColor", "_Color", "_EmissionColor" })
                    if (m.HasProperty(prop)) { var c = m.GetColor(prop); sb.Append(",").Append(Q(prop)).Append($":[{F(c.r)},{F(c.g)},{F(c.b)},{F(c.a)}]"); }
                sb.Append('}');
            }
            // textures under Assets/Art/Generated: proof that Unity imported the generated images
            sb.Append("},\"generated_textures\":{");
            first = true;
            if (hasArt) foreach (var guid in AssetDatabase.FindAssets("t:Texture2D", new[] { GeneratedDir }))
            {
                var tp = AssetDatabase.GUIDToAssetPath(guid);
                var tex = AssetDatabase.LoadAssetAtPath<Texture2D>(tp);
                if (tex == null) continue;
                if (!first) sb.Append(','); first = false;
                sb.Append(Q(tp)).Append($":{{\"width\":{tex.width},\"height\":{tex.height}}}");
            }
            // 3D models under Assets/Art/Generated (OBJ from the artist's image-to-3D tool) with triangle counts
            sb.Append("},\"generated_models\":{");
            first = true;
            if (hasArt) foreach (var guid in AssetDatabase.FindAssets("t:Model", new[] { GeneratedDir }))
            {
                var mp = AssetDatabase.GUIDToAssetPath(guid);
                int tris = AssetDatabase.LoadAllAssetsAtPath(mp).OfType<Mesh>().Sum(m => m.triangles.Length / 3);
                if (!first) sb.Append(','); first = false;
                sb.Append(Q(mp)).Append($":{{\"triangles\":{tris}}}");
            }
            sb.Append("}");
            // level layout: grid, road points, which cells are road and whether the terrain paint agrees
            sb.Append(",\"level\":").Append(LevelJson());
            sb.Append("}");
            Finish(outPath, sb.ToString(), 0);
        }
        catch (Exception e) { Finish(outPath, "{\"error\":" + Q(e.ToString()) + "}", 1); }
    }

    static Type TypeByName(string n) => TypeCache.GetTypesDerivedFrom<Component>().FirstOrDefault(t => t.Name == n);

    // ---------- Edit: apply a list of property edits ----------
    // Edits file: one edit per line: target \t component \t propertyPath \t op \t value
    //   target: "scene" (main scene) or a prefab asset path
    //   op: set | resize | duplicate_prefab / copy_asset (component=-, path=-, value=new path)
    //       material (target = .mat, path = shader property, value = texture path | [r,g,b,a] | number)
    //   component "Type@ChildName" picks the component on a child object with that name
    public static void Edit()
    {
        string outPath = Arg("-bridgeOut");
        var log = new List<string>();
        try
        {
            var lines = File.ReadAllLines(Arg("-bridgeArgs")).Where(l => l.Trim().Length > 0).ToList();
            bool sceneDirty = false;
            var scene = EditorSceneManager.OpenScene(MainScene);
            foreach (var line in lines)
            {
                var f = line.Split('\t');
                if (f.Length < 5) throw new Exception("bad edit line: " + line);
                string target = f[0], comp = f[1], path = f[2], op = f[3], value = f[4];
                if (op == "duplicate_prefab" || op == "copy_asset")
                {
                    EnsureFolder(Path.GetDirectoryName(value).Replace('\\', '/'));
                    if (!AssetDatabase.CopyAsset(target, value)) throw new Exception($"copy {target} -> {value} failed");
                    log.Add($"copied {target} -> {value}");
                    continue;
                }
                if (op == "add_model")
                {
                    // target = prefab, comp = name of the new child, value = "<model>|<material or ->|<height or auto>".
                    // The model (1 unit high, from art3d) stands where the prefab's current visible meshes stand
                    // and, with "auto", gets their height. Hiding the old meshes is a separate edit (m_Enabled = 0).
                    var a = value.Split('|');
                    var model = AssetDatabase.LoadAssetAtPath<GameObject>(a[0]) ?? throw new Exception("no model " + a[0] + " (OBJ/FBX in Assets?)");
                    var root = PrefabUtility.LoadPrefabContents(target);
                    var olds = root.GetComponentsInChildren<Renderer>(false).Where(r => r.enabled && !(r is ParticleSystemRenderer)).ToList();
                    var b = new Bounds(root.transform.position, Vector3.zero);
                    for (int i = 0; i < olds.Count; i++) { if (i == 0) b = olds[i].bounds; else b.Encapsulate(olds[i].bounds); }
                    float h = a.Length > 2 && a[2] != "auto" ? float.Parse(a[2], System.Globalization.CultureInfo.InvariantCulture)
                                                           : (b.size.y > 0.01f ? b.size.y : 1f);
                    var go = UnityEngine.Object.Instantiate(model);
                    go.name = comp;
                    go.transform.SetParent(root.transform, false);
                    go.transform.localScale = Vector3.one * (h / Mathf.Max(1e-4f, root.transform.lossyScale.y));
                    go.transform.position = olds.Count > 0 ? new Vector3(b.center.x, b.min.y, b.center.z) : root.transform.position;
                    if (a.Length > 1 && a[1] != "-" && a[1] != "")
                    {
                        var mat = AssetDatabase.LoadAssetAtPath<Material>(a[1]) ?? throw new Exception("no material " + a[1]);
                        foreach (var r in go.GetComponentsInChildren<Renderer>(true)) r.sharedMaterials = Enumerable.Repeat(mat, r.sharedMaterials.Length).ToArray();
                    }
                    log.Add($"{target}: added model {a[0]} as '{comp}', height {h:0.##}, at {go.transform.localPosition}");
                    PrefabUtility.SaveAsPrefabAsset(root, target);
                    PrefabUtility.UnloadPrefabContents(root);
                    continue;
                }
                if (op == "active")
                {
                    // target = prefab, comp = child object name, value = "true" | "false": turns the whole object on or off
                    var root = PrefabUtility.LoadPrefabContents(target);
                    var t = root.GetComponentsInChildren<Transform>(true).FirstOrDefault(x => x.gameObject.name == comp)
                            ?? throw new Exception($"no object {comp} in {target}");
                    bool before = t.gameObject.activeSelf, on = value == "true" || value == "1";
                    t.gameObject.SetActive(on);
                    log.Add($"{target}: object {comp} active {before.ToString().ToLower()} -> {on.ToString().ToLower()}");
                    PrefabUtility.SaveAsPrefabAsset(root, target);
                    PrefabUtility.UnloadPrefabContents(root);
                    continue;
                }
                if (op == "material")
                {
                    // target = material asset, path = shader property (_BaseMap, _BaseColor, _Smoothness...), value = texture path / color / number
                    var m = AssetDatabase.LoadAssetAtPath<Material>(target) ?? throw new Exception("no material " + target);
                    if (!m.HasProperty(path)) throw new Exception($"material {target} has no property {path} (shader {m.shader.name})");
                    var inv = System.Globalization.CultureInfo.InvariantCulture;
                    if (value == "null") m.SetTexture(path, null);
                    else if (value.StartsWith("Assets/"))
                    {
                        var tex = AssetDatabase.LoadAssetAtPath<Texture>(value) ?? throw new Exception("no texture " + value + " (is the file in Assets and a PNG/JPG?)");
                        m.SetTexture(path, tex);
                        if (path == "_BaseMap" && m.HasProperty("_MainTex")) m.SetTexture("_MainTex", tex);
                        if (path == "_EmissionMap")
                        {
                            // an emission map does nothing until the keyword is on and the colour is not black
                            m.EnableKeyword("_EMISSION");
                            m.globalIlluminationFlags = MaterialGlobalIlluminationFlags.RealtimeEmissive;
                            if (m.HasProperty("_EmissionColor") && m.GetColor("_EmissionColor").maxColorComponent < 0.01f)
                                m.SetColor("_EmissionColor", Color.white);
                        }
                    }
                    else if (value.StartsWith("["))
                    {
                        var a = value.Trim('[', ']').Split(',').Select(x => float.Parse(x, inv)).ToArray();
                        m.SetColor(path, new Color(a[0], a[1], a[2], a.Length > 3 ? a[3] : 1f));
                    }
                    else m.SetFloat(path, float.Parse(value, inv));
                    EditorUtility.SetDirty(m);
                    log.Add($"material {target}.{path} = {value}");
                    continue;
                }
                // "MeshRenderer@ChildName" = the component on a child object with that name
                string child = null;
                if (comp.Contains("@")) { child = comp.Substring(comp.IndexOf('@') + 1); comp = comp.Substring(0, comp.IndexOf('@')); }
                Component c; GameObject prefabRoot = null;
                if (target == "scene")
                {
                    var t = TypeByName(comp) ?? throw new Exception("no type " + comp);
                    c = UnityEngine.Object.FindAnyObjectByType(t) as Component ?? throw new Exception("no " + comp + " in scene");
                }
                else
                {
                    prefabRoot = PrefabUtility.LoadPrefabContents(target);
                    c = prefabRoot.GetComponentsInChildren<Component>(true).FirstOrDefault(x => x != null && x.GetType().Name == comp
                            && (child == null || x.gameObject.name == child))
                        ?? throw new Exception($"no {comp}{(child == null ? "" : " on " + child)} in {target}");
                }
                var so = new SerializedObject(c);
                var p = so.FindProperty(path) ?? throw new Exception($"no property {path} on {comp}");
                string before = PropJson(p.Copy(), 0);
                if (op == "resize") { p.arraySize = int.Parse(value); }
                else SetValue(p, value);
                so.ApplyModifiedPropertiesWithoutUndo();
                log.Add($"{target} {comp}.{path}: {before} -> {PropJson(so.FindProperty(path), 0)}");
                if (prefabRoot != null) { PrefabUtility.SaveAsPrefabAsset(prefabRoot, target); PrefabUtility.UnloadPrefabContents(prefabRoot); }
                else sceneDirty = true;
            }
            if (sceneDirty) { EditorSceneManager.MarkSceneDirty(scene); EditorSceneManager.SaveScene(scene); }
            AssetDatabase.SaveAssets();
            Finish(outPath, "{\"ok\":true,\"log\":[" + string.Join(",", log.Select(Q)) + "]}", 0);
        }
        catch (Exception e) { Finish(outPath, "{\"ok\":false,\"error\":" + Q(e.Message) + ",\"log\":[" + string.Join(",", log.Select(Q)) + "]}", 1); }
    }

    static void SetValue(SerializedProperty p, string v)
    {
        var inv = System.Globalization.CultureInfo.InvariantCulture;
        switch (p.propertyType)
        {
            case SerializedPropertyType.Integer: p.longValue = long.Parse(v); break;
            case SerializedPropertyType.Boolean: p.boolValue = v == "true" || v == "1"; break;
            case SerializedPropertyType.Float: p.floatValue = float.Parse(v, inv); break;
            case SerializedPropertyType.String: p.stringValue = v; break;
            case SerializedPropertyType.Enum:
                int idx = Array.IndexOf(p.enumNames, v);
                p.enumValueIndex = idx >= 0 ? idx : int.Parse(v); break;
            case SerializedPropertyType.ObjectReference:
                p.objectReferenceValue = v == "null" ? null : (AssetDatabase.LoadMainAssetAtPath(v) ?? throw new Exception("no asset " + v));
                // prefab component fields want the component, not the GameObject
                if (p.objectReferenceValue is GameObject go && p.type.Contains("PPtr<$") && !p.type.Contains("GameObject"))
                {
                    var want = p.type.Substring(5).TrimEnd('>');
                    var comp = go.GetComponents<Component>().FirstOrDefault(x => x.GetType().Name == want);
                    if (comp != null) p.objectReferenceValue = comp;
                }
                break;
            case SerializedPropertyType.Color:
            {
                var a = v.Trim('[', ']').Split(',').Select(x => float.Parse(x, inv)).ToArray();
                p.colorValue = new Color(a[0], a[1], a[2], a.Length > 3 ? a[3] : 1f); break;
            }
            default: throw new Exception($"unsupported type {p.propertyType} for {p.propertyPath}");
        }
    }

    // ---------- Preview: render one prefab to a PNG (QA / artist look at the asset itself) ----------
    // -bridgeArgs <prefab path> -previewOut <png>
    public static void Preview()
    {
        string outPath = Arg("-bridgeOut");
        try
        {
            string prefabPath = Arg("-bridgeArgs"), png = Arg("-previewOut");
            var prefab = AssetDatabase.LoadAssetAtPath<GameObject>(prefabPath) ?? throw new Exception("no prefab " + prefabPath);
            EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
            var go = (GameObject)PrefabUtility.InstantiatePrefab(prefab);
            foreach (var a in go.GetComponentsInChildren<Animator>()) a.Update(0.4f);
            var rs = go.GetComponentsInChildren<Renderer>().Where(r => !(r is ParticleSystemRenderer)).ToList();
            if (rs.Count == 0) throw new Exception("prefab has no renderers");
            var b = rs[0].bounds; foreach (var r in rs) b.Encapsulate(r.bounds);
            var light = new GameObject("Light").AddComponent<Light>();
            light.type = LightType.Directional; light.intensity = 1.3f;
            light.transform.rotation = Quaternion.Euler(45f, -30f, 0f);
            RenderSettings.ambientMode = UnityEngine.Rendering.AmbientMode.Flat;
            RenderSettings.ambientLight = new Color(0.55f, 0.55f, 0.6f);
            var cam = new GameObject("Cam").AddComponent<Camera>();
            cam.clearFlags = CameraClearFlags.SolidColor;
            cam.backgroundColor = new Color(0.15f, 0.17f, 0.24f);
            cam.fieldOfView = 30f;
            float dist = b.extents.magnitude / Mathf.Sin(15f * Mathf.Deg2Rad) * 1.05f;
            cam.transform.rotation = Quaternion.Euler(20f, 200f, 0f);
            cam.transform.position = b.center - cam.transform.forward * dist;
            cam.nearClipPlane = 0.01f; cam.farClipPlane = dist * 4f;
            var rt = new RenderTexture(512, 512, 24, RenderTextureFormat.ARGB32) { antiAliasing = 4 };
            cam.targetTexture = rt;
            cam.Render();
            RenderTexture.active = rt;
            var tex = new Texture2D(512, 512, TextureFormat.RGB24, false);
            tex.ReadPixels(new Rect(0, 0, 512, 512), 0, 0); tex.Apply();
            RenderTexture.active = null;
            File.WriteAllBytes(png, tex.EncodeToPNG());
            Finish(outPath, "{\"ok\":true,\"png\":" + Q(png) + "}", 0);
        }
        catch (Exception e) { Finish(outPath, "{\"ok\":false,\"error\":" + Q(e.Message) + "}", 1); }
    }

    // ---------- Build: macOS player of the main scene ----------
    public static void Build()
    {
        string outPath = Arg("-bridgeOut");
        string app = Arg("-buildPath", "Builds/TD.app");
        // The probe runs the player hidden, so it must keep running without focus.
        // Restored right after the build so the project settings stay unchanged.
        bool bg = PlayerSettings.runInBackground;
        PlayerSettings.runInBackground = true;
        BuildReport report;
        try
        {
            report = BuildPipeline.BuildPlayer(new BuildPlayerOptions
            {
                scenes = new[] { MainScene },
                locationPathName = app,
                target = BuildTarget.StandaloneOSX,
                options = BuildOptions.None
            });
        }
        finally { PlayerSettings.runInBackground = bg; }
        var s = report.summary;
        var errors = report.steps.SelectMany(st => st.messages).Where(m => m.type == LogType.Error || m.type == LogType.Exception)
            .Select(m => m.content).Take(20).ToList();
        Finish(outPath, "{\"result\":" + Q(s.result.ToString()) + ",\"seconds\":" + F((float)s.totalTime.TotalSeconds) +
            ",\"errors\":[" + string.Join(",", errors.Select(Q)) + "]}", s.result == BuildResult.Succeeded ? 0 : 1);
    }
}
