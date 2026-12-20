// Hidden tests: copied into the project by the eval runner AFTER the agents finish,
// so the agents never see them (same idea as SWE-bench hidden tests).
using System.Collections.Generic;
using System.Reflection;
using NUnit.Framework;
using UnityEngine;
using UnityEngine.TestTools;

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

    [Test]
    public void Armor_ReducesEachHitButAtLeastOne()
    {
        var trash = new List<GameObject>();
        try
        {
            var e = MakeEnemy(100f, Vector3.zero, trash);
            var f = typeof(Enemy).GetField("armor", Any);
            Assert.IsNotNull(f, "Enemy has a serialized field 'armor'");
            f.SetValue(e, System.Convert.ChangeType(5, f.FieldType));
            e.TakeDamage(12f);
            Assert.AreEqual(93f, e.Health, 0.01f, "armor 5: a 12 damage hit does 7");
            e.TakeDamage(3f);
            Assert.AreEqual(92f, e.Health, 0.01f, "a hit always does at least 1 damage");
            f.SetValue(e, System.Convert.ChangeType(0, f.FieldType));
            e.TakeDamage(10f);
            Assert.AreEqual(82f, e.Health, 0.01f, "armor 0: full damage");
        }
        finally { Cleanup(trash); }
    }

    // Tower list in a shuffled order: the upgrade must be found by name, not by "next index".
    static TowerPlacer MakePlacer(List<GameObject> trash)
    {
        var go = new GameObject("placer");
        trash.Add(go);
        var placer = go.AddComponent<TowerPlacer>();     // edit mode: Awake/Start do not run
        var list = new List<TowerPlacer.TowerOption>();
        foreach (var (n, c) in new[] { ("Fire LV2", 150), ("Base LV1", 50), ("Ice LV1", 75), ("Base LV2", 100),
                                       ("Fire LV1", 75), ("Ice LV2", 150), ("Poison LV1", 60) })
        {
            var prefab = new GameObject(n);   // a real option always has a prefab; code may rightly skip ones without
            trash.Add(prefab);
            list.Add(new TowerPlacer.TowerOption { name = n, prefab = prefab, cost = c });
        }
        typeof(TowerPlacer).GetField("towers", Any).SetValue(placer, list);
        return placer;
    }

    static int CallInt(object o, string method, int arg)
    {
        var m = o.GetType().GetMethod(method, Any);
        Assert.IsNotNull(m, "TowerPlacer has a method " + method + "(int)");
        return (int)m.Invoke(o, new object[] { arg });
    }

    [Test]
    public void Upgrade_FindsNextLevelByName()
    {
        var trash = new List<GameObject>();
        try
        {
            var p = MakePlacer(trash);
            Assert.AreEqual(3, CallInt(p, "UpgradeIndex", 1), "Base LV1 -> Base LV2");
            Assert.AreEqual(0, CallInt(p, "UpgradeIndex", 4), "Fire LV1 -> Fire LV2");
            Assert.AreEqual(5, CallInt(p, "UpgradeIndex", 2), "Ice LV1 -> Ice LV2");
            Assert.AreEqual(-1, CallInt(p, "UpgradeIndex", 3), "LV2 has no upgrade");
            Assert.AreEqual(-1, CallInt(p, "UpgradeIndex", 6), "Poison LV1 has no LV2");
        }
        finally { Cleanup(trash); }
    }

    [Test]
    public void Upgrade_CostsThePriceDifference()
    {
        var trash = new List<GameObject>();
        try
        {
            var p = MakePlacer(trash);
            Assert.AreEqual(50, CallInt(p, "UpgradeCost", 1), "Base: 100 - 50");
            Assert.AreEqual(75, CallInt(p, "UpgradeCost", 2), "Ice: 150 - 75");
            Assert.AreEqual(-1, CallInt(p, "UpgradeCost", 0), "no upgrade -> -1");
        }
        finally { Cleanup(trash); }
    }

    [Test]
    public void Death_RewardIsPaidOnce()
    {
        var trash = new List<GameObject>();
        LogAssert.ignoreFailingMessages = true;    // Destroy() in edit mode logs an error, that is not the point here
        try
        {
            var e = MakeEnemy(10f, Vector3.zero, trash);
            int died = 0;
            e.Died += _ => died++;
            e.TakeDamage(20f);    // splash and a direct hit in the same frame
            e.TakeDamage(20f);
            Assert.AreEqual(1, died, "Died fires once, so the kill reward is paid once");
        }
        finally { LogAssert.ignoreFailingMessages = false; Cleanup(trash); }
    }
}
