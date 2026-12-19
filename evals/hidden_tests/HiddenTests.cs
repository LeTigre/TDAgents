// Hidden tests: copied into the project by the eval runner AFTER the agents finish,
// so the agents never see them (same idea as SWE-bench hidden tests).
using System.Collections.Generic;
using System.Reflection;
using NUnit.Framework;
using UnityEngine;

public class HiddenTests
{
    static readonly BindingFlags Any = BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance | BindingFlags.Static;

    static Enemy MakeEnemy(float health, Vector3 pos, List<GameObject> trash)
    {
        var go = new GameObject("enemy");
        trash.Add(go);
        go.transform.position = pos;
        var e = go.AddComponent<Enemy>();
        typeof(Enemy).GetProperty("Health").SetValue(e, health);
        var all = (List<Enemy>)typeof(Enemy).GetField("all", Any).GetValue(null);
        if (!all.Contains(e)) all.Add(e);
        return e;
    }

    static void Cleanup(List<GameObject> trash)
    {
        var all = (List<Enemy>)typeof(Enemy).GetField("all", Any).GetValue(null);
        foreach (var go in trash)
        {
            var e = go.GetComponent<Enemy>();
            if (e != null) all.Remove(e);
            Object.DestroyImmediate(go);
        }
    }

    [Test]
    public void Baseline_EnemyTakesDamage()
    {
        var trash = new List<GameObject>();
        try
        {
            var e = MakeEnemy(100f, Vector3.zero, trash);
            e.TakeDamage(10f);
            Assert.AreEqual(90f, e.Health, 0.01f);
        }
        finally { Cleanup(trash); }
    }

    [Test]
    public void SlowBonus_SlowedEnemyTakes25PercentMoreDamage()
    {
        var trash = new List<GameObject>();
        try
        {
            var e = MakeEnemy(100f, Vector3.zero, trash);
            e.TakeDamage(10f);
            Assert.AreEqual(90f, e.Health, 0.01f, "an enemy that is not slowed takes normal damage");
            e.ApplySlow(0.5f, 1000f);
            e.TakeDamage(10f);
            Assert.AreEqual(77.5f, e.Health, 0.01f, "a slowed enemy takes +25% damage");
        }
        finally { Cleanup(trash); }
    }

    [Test]
    public void Weakest_TargetsEnemyWithLowestHealth()
    {
        var trash = new List<GameObject>();
        try
        {
            var mode = System.Enum.Parse(typeof(TargetMode), "Weakest");
            var tgo = new GameObject("tower");
            trash.Add(tgo);
            var tower = tgo.AddComponent<Tower>();
            typeof(Tower).GetField("targetMode", Any).SetValue(tower, mode);
            MakeEnemy(80f, new Vector3(1, 0, 0), trash);
            var weak = MakeEnemy(30f, new Vector3(2, 0, 0), trash);
            MakeEnemy(50f, new Vector3(0, 0, 1), trash);
            MakeEnemy(5f, new Vector3(500, 0, 0), trash); // out of range
            var target = typeof(Tower).GetMethod("FindTarget", Any).Invoke(tower, null);
            Assert.AreSame(weak, target);
        }
        finally { Cleanup(trash); }
    }
}
