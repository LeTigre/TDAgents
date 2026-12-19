// Level layout for the level-designer agent: read the road, rebuild it from a list of corner cells, render it from above.
// The road the enemies walk is several things that must agree, and SetLevel changes all of them together:
//   EnemyPath children (the points enemies walk), Path/Segment boxes (NoBuildZone: no towers on the road),
//   the terrain paint (cobblestone road on the field), pebbles along the road edges and small field decor.
// The entry (left) and exit (right) stay where they are: outside the build field the road runs through the forest.
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;

public static partial class AgentBridge
{
    const float RoadHalf = 2.5f;      // road is one cell (5 units) wide
    const float EdgeBlend = 1.5f;     // painted edge between road and field

    struct Grid { public Vector2 origin; public Vector2Int size; public float cell; }

    static Grid ReadGrid()
    {
        var placer = UnityEngine.Object.FindAnyObjectByType(TypeByName("TowerPlacer")) as Component;
        var so = new SerializedObject(placer);
        var o = so.FindProperty("gridOrigin").vector3Value;
        return new Grid { origin = new Vector2(o.x, o.z), size = so.FindProperty("gridSize").vector2IntValue,
                          cell = so.FindProperty("cellSize").floatValue };
    }

    static Vector2 CellCenter(Grid g, int c, int r) => g.origin + new Vector2((c + 0.5f) * g.cell, (r + 0.5f) * g.cell);

    static Transform PathRoot() => (UnityEngine.Object.FindAnyObjectByType(TypeByName("EnemyPath")) as Component).transform;

    static List<Vector2> PathPoints() =>
        Enumerable.Range(0, PathRoot().childCount).Select(i => { var p = PathRoot().GetChild(i).position; return new Vector2(p.x, p.z); }).ToList();

    // distance from p to the road leg a-b drawn as a rectangle one road wide, with square ends
    static float LegDistance(Vector2 p, Vector2 a, Vector2 b, out float across, out float along)
    {
        var dir = (b - a).normalized; var n = new Vector2(-dir.y, dir.x);
        float len = (b - a).magnitude;
        along = Vector2.Dot(p - a, dir); across = Vector2.Dot(p - a, n);
        float outAlong = Mathf.Max(0f, Mathf.Max(-RoadHalf - along, along - (len + RoadHalf)));
        float outAcross = Mathf.Max(0f, Mathf.Abs(across) - RoadHalf);
        return Mathf.Sqrt(outAlong * outAlong + outAcross * outAcross);
    }

    static float RoadDistance(Vector2 p, List<Vector2> pts, out float across, out float along, out int leg)
    {
        float best = float.MaxValue; across = along = 0; leg = -1;
        for (int i = 0; i + 1 < pts.Count; i++)
        {
            float d = LegDistance(p, pts[i], pts[i + 1], out var ac, out var al);
            if (d < best - 1e-4f || (Mathf.Abs(d - best) < 1e-4f && Mathf.Abs(ac) < Mathf.Abs(across))) { best = d; across = ac; along = al; leg = i; }
        }
        return best;
    }

    static Terrain MainTerrain() => Terrain.activeTerrain ?? UnityEngine.Object.FindAnyObjectByType<Terrain>();

    static Vector2Int AlphaPixel(Terrain t, Vector2 w)
    {
        var td = t.terrainData; var tp = t.transform.position;
        return new Vector2Int(Mathf.RoundToInt((w.x - tp.x) / td.size.x * (td.alphamapWidth - 1)),
                              Mathf.RoundToInt((w.y - tp.z) / td.size.z * (td.alphamapHeight - 1)));
    }

    static Vector2 AlphaWorld(Terrain t, int x, int y)
    {
        var td = t.terrainData; var tp = t.transform.position;
        return new Vector2(tp.x + x / (float)(td.alphamapWidth - 1) * td.size.x, tp.z + y / (float)(td.alphamapHeight - 1) * td.size.z);
    }

    static int Dominant(float[,,] a, Vector2Int px)
    {
        int best = 0; for (int l = 1; l < a.GetLength(2); l++) if (a[px.y, px.x, l] > a[px.y, px.x, best]) best = l;
        return best;
    }

    // ---------- read: grid, road points, which cells are road, and whether the terrain paint agrees ----------
    static string LevelJson()
    {
        var g = ReadGrid(); var pts = PathPoints(); var t = MainTerrain();
        var a = t.terrainData.GetAlphamaps(0, 0, t.terrainData.alphamapWidth, t.terrainData.alphamapHeight);
        // the road layer: what is painted on the entry road in the forest, which never changes
        int roadLayer = Dominant(a, AlphaPixel(t, new Vector2(g.origin.x - 6f, pts[0].y)));
        var rows = new List<string>(); int agree = 0, total = 0;
        for (int r = g.size.y - 1; r >= 0; r--)
        {
            var row = new StringBuilder();
            for (int c = 0; c < g.size.x; c++)
            {
                var cc = CellCenter(g, c, r);
                bool road = RoadDistance(cc, pts, out _, out _, out _) < 0.01f;
                bool painted = Dominant(a, AlphaPixel(t, cc)) == roadLayer;
                row.Append(road ? (painted ? '#' : '?') : (painted ? '!' : '.'));
                total++; if (road == painted) agree++;
            }
            rows.Add(row.ToString());
        }
        var layers = t.terrainData.terrainLayers.Select(l => l == null ? "null" : l.name).ToList();
        var sb = new StringBuilder("{");
        sb.Append($"\"grid_origin\":[{F(g.origin.x)},{F(g.origin.y)}],\"grid_size\":[{g.size.x},{g.size.y}],\"cell_size\":{F(g.cell)}");
        sb.Append(",\"path_points\":[").Append(string.Join(",", pts.Select(p => $"[{F(p.x)},{F(p.y)}]"))).Append(']');
        sb.Append(",\"terrain_layers\":[").Append(string.Join(",", layers.Select(Q))).Append($"],\"road_layer\":{roadLayer}");
        sb.Append(",\"paint_map\":[").Append(string.Join(",", rows.Select(Q))).Append(']');
        sb.Append($",\"paint_agrees\":{F(agree / (float)total)}");
        sb.Append($",\"no_build_boxes\":{PathBoxes().Count}");
        return sb.Append('}').ToString();
    }

    static List<Transform> PathBoxes()
    {
        var root = GameObject.Find("Path");
        return root == null ? new List<Transform>() : Enumerable.Range(0, root.transform.childCount).Select(i => root.transform.GetChild(i)).ToList();
    }

    // ---------- SetLevel: -bridgeArgs file with "c,r;c,r;..." corner cells (validated in Python first) ----------
    public static void SetLevel()
    {
        string outPath = Arg("-bridgeOut");
        var log = new List<string>();
        try
        {
            var scene = EditorSceneManager.OpenScene(MainScene);
            var g = ReadGrid();
            var corners = File.ReadAllText(Arg("-bridgeArgs")).Trim().Split(';').Where(s => s.Length > 0)
                .Select(s => s.Split(',').Select(int.Parse).ToArray()).Select(v => CellCenter(g, v[0], v[1])).ToList();
            var root = PathRoot();
            var oldPts = PathPoints();
            var first = root.GetChild(0); var last = root.GetChild(root.childCount - 1);
            if (Mathf.Abs(corners[0].y - first.position.z) > 0.01f || Mathf.Abs(corners[corners.Count - 1].y - last.position.z) > 0.01f)
                throw new Exception("the first corner must be on the entry row and the last on the exit row");
            var newPts = new List<Vector2> { new Vector2(first.position.x, first.position.z) };
            newPts.AddRange(corners);
            newPts.Add(new Vector2(last.position.x, last.position.z));

            // 1. path points: keep the first and last (in the forest), rebuild the corners in between
            float y = root.childCount > 2 ? root.GetChild(1).position.y : 0f;
            var template = root.GetChild(1).gameObject;
            var middle = Enumerable.Range(1, root.childCount - 2).Select(i => root.GetChild(i).gameObject).ToList();
            for (int i = 0; i < corners.Count; i++)
            {
                var go = UnityEngine.Object.Instantiate(template, root);
                go.transform.position = new Vector3(corners[i].x, y, corners[i].y);
            }
            foreach (var m in middle) UnityEngine.Object.DestroyImmediate(m);
            last.SetAsLastSibling();
            for (int i = 0; i < root.childCount; i++) root.GetChild(i).name = "Point " + i;
            log.Add($"path: {root.childCount} points, corners at {string.Join(" ", corners.Select(c => $"({F(c.x)},{F(c.y)})"))}");

            // 2. no-build boxes: one box per leg, a road wide, inside the forest edge (|x| <= 40 like the original)
            var boxes = PathBoxes();
            var boxTemplate = boxes[0].gameObject; var boxParent = boxes[0].parent;
            float limit = Mathf.Abs(g.origin.x) + 10f;
            var made = new List<GameObject>();
            for (int i = 0; i + 1 < newPts.Count; i++)
            {
                Vector2 a = newPts[i], b = newPts[i + 1];
                a.x = Mathf.Clamp(a.x, -limit, limit); b.x = Mathf.Clamp(b.x, -limit, limit);
                var go = UnityEngine.Object.Instantiate(boxTemplate, boxParent);
                var mid = (a + b) / 2f; bool horiz = Mathf.Abs(a.y - b.y) < 0.01f;
                float len = (b - a).magnitude + 2 * RoadHalf - 0.1f;
                go.transform.position = new Vector3(mid.x, boxTemplate.transform.position.y, mid.y);
                go.transform.rotation = Quaternion.identity;
                go.transform.localScale = new Vector3(horiz ? len : 2 * RoadHalf - 0.1f, boxTemplate.transform.localScale.y, horiz ? 2 * RoadHalf - 0.1f : len);
                made.Add(go);
            }
            foreach (var b in boxes) UnityEngine.Object.DestroyImmediate(b.gameObject);
            for (int i = 0; i < made.Count; i++) made[i].name = "Segment " + i;
            log.Add($"no-build boxes: {made.Count}");

            // 3. terrain paint inside the build field: road texture along the new road, field texture where the old road was.
            //    Pixels are copied from places that never change (a straight piece of the old road, a field corner),
            //    so the new road has the same stones and edges as the old one.
            var t = MainTerrain(); var td = t.terrainData;
            int W = td.alphamapWidth, H = td.alphamapHeight, L = td.alphamapLayers;
            var src = td.GetAlphamaps(0, 0, W, H); var dst = (float[,,])src.Clone();
            // reference road: the longest horizontal leg of the old road inside the field (away from its corners)
            int refLeg = -1; float refLen = 0;
            for (int i = 0; i + 1 < oldPts.Count; i++)
                if (Mathf.Abs(oldPts[i].y - oldPts[i + 1].y) < 0.01f)
                {
                    float x0 = Mathf.Max(Mathf.Min(oldPts[i].x, oldPts[i + 1].x), g.origin.x), x1 = Mathf.Min(Mathf.Max(oldPts[i].x, oldPts[i + 1].x), g.origin.x + g.size.x * g.cell);
                    if (x1 - x0 > refLen) { refLen = x1 - x0; refLeg = i; }
                }
            if (refLeg < 0 || refLen < 12f) throw new Exception("no straight road piece to copy the road paint from");
            float rz = oldPts[refLeg].y;
            float rx0 = Mathf.Max(Mathf.Min(oldPts[refLeg].x, oldPts[refLeg + 1].x), g.origin.x) + RoadHalf + EdgeBlend + 1f;
            float rx1 = Mathf.Min(Mathf.Max(oldPts[refLeg].x, oldPts[refLeg + 1].x), g.origin.x + g.size.x * g.cell) - RoadHalf - EdgeBlend - 1f;
            float period = Mathf.Max(4f, rx1 - rx0);
            // reference field: the 2x2 cell block, clear of the old road, where the field layer (the one painted on
            // most non-road cells) covers the most pixels: the field corners have grass painted into them
            var votes = new int[L];
            for (int c = 0; c < g.size.x; c++) for (int r = 0; r < g.size.y; r++)
            {
                var cc = CellCenter(g, c, r);
                if (RoadDistance(cc, oldPts, out _, out _, out _) > RoadHalf) votes[Dominant(src, AlphaPixel(t, cc))]++;
            }
            int fieldLayer = Array.IndexOf(votes, votes.Max());
            Vector2 fieldRef = CellCenter(g, 0, 0); float bestScore = -1;
            // one cell, scored by the share of its pixels that are almost pure field (no grass blended in)
            for (int c = 0; c < g.size.x; c++) for (int r = 0; r < g.size.y; r++)
            {
                var cc = CellCenter(g, c, r);
                float d = RoadDistance(cc, oldPts, out _, out _, out _);
                if (d < g.cell / 2f + EdgeBlend) continue;
                int pure = 0, n = 0;
                for (float dx = -g.cell / 2f; dx <= g.cell / 2f; dx += 0.25f) for (float dz = -g.cell / 2f; dz <= g.cell / 2f; dz += 0.25f)
                { var px0 = AlphaPixel(t, cc + new Vector2(dx, dz)); if (src[px0.y, px0.x, fieldLayer] >= 0.95f) pure++; n++; }
                float score = pure / (float)n + d * 0.0001f;
                if (score > bestScore) { bestScore = score; fieldRef = cc; }
            }
            if (bestScore < 0.6f) throw new Exception("no clean field cell to copy the field paint from");
            log.Add($"paint sources: road from the old leg at z={F(rz)}, field ({td.terrainLayers[fieldLayer].name}, {bestScore:P0} pure) from the cell at ({F(fieldRef.x)},{F(fieldRef.y)})");
            float fx0 = fieldRef.x - g.cell / 2f, fz0 = fieldRef.y - g.cell / 2f, fp = g.cell;
            int roadPx = 0, freedPx = 0;
            var fieldMin = g.origin; var fieldMax = g.origin + new Vector2(g.size.x, g.size.y) * g.cell;
            for (int py = 0; py < H; py++) for (int px = 0; px < W; px++)
            {
                var w = AlphaWorld(t, px, py);
                if (w.x < fieldMin.x || w.x > fieldMax.x || w.y < fieldMin.y || w.y > fieldMax.y) continue;
                float dn = RoadDistance(w, newPts, out var across, out var along, out var leg);
                float dold = RoadDistance(w, oldPts, out _, out _, out _);
                Vector2 s;
                if (dn <= EdgeBlend)
                {
                    // the road (and its soft edge) at the same distance from the centre line, from the reference piece
                    float acr = Mathf.Sign(across == 0 ? 1 : across) * (dn > 0 ? RoadHalf + dn : Mathf.Min(Mathf.Abs(across), RoadHalf));
                    s = new Vector2(rx0 + Mathf.Repeat(along, period), rz + acr);
                    roadPx++;
                }
                else if (dold <= EdgeBlend + 0.5f)
                {
                    s = new Vector2(fx0 + Mathf.Repeat(w.x - fx0, fp), fz0 + Mathf.Repeat(w.y - fz0, fp));
                    freedPx++;
                }
                else continue;
                var sp = AlphaPixel(t, s);
                for (int l = 0; l < L; l++) dst[py, px, l] = src[sp.y, sp.x, l];
            }
            td.SetAlphamaps(0, 0, dst);
            EditorUtility.SetDirty(td);
            log.Add($"terrain paint: {roadPx} road pixels, {freedPx} old-road pixels back to field");

            // 4. decor inside the field: pebbles follow the new road edges, small details leave the road
            var rnd = new System.Random(corners.Count * 7919 + (int)(corners.Sum(c => c.x * 31 + c.y)));
            bool InField(Vector3 p) => p.x > fieldMin.x && p.x < fieldMax.x && p.z > fieldMin.y && p.z < fieldMax.y;
            var edge = GameObject.Find("RoadEdge"); int pebblesOut = 0, pebblesIn = 0;
            if (edge != null)
            {
                var inField = Enumerable.Range(0, edge.transform.childCount).Select(i => edge.transform.GetChild(i).gameObject)
                    .Where(o => InField(o.transform.position)).ToList();
                var kinds = inField.Select(o => PrefabUtility.GetCorrespondingObjectFromSource(o)).Where(p => p != null).Distinct().ToList();
                float py0 = inField.Count > 0 ? inField.Average(o => o.transform.position.y) : 0f;
                var scale = inField.Count > 0 ? inField[0].transform.localScale : Vector3.one;
                foreach (var o in inField) { UnityEngine.Object.DestroyImmediate(o); pebblesOut++; }
                if (kinds.Count > 0)
                    for (int i = 0; i + 1 < newPts.Count; i++)
                    {
                        Vector2 a = newPts[i], b = newPts[i + 1]; var dir = (b - a).normalized; var n = new Vector2(-dir.y, dir.x);
                        for (float s = 0; s < (b - a).magnitude; s += 2.5f + (float)rnd.NextDouble() * 3f)
                            foreach (int side in new[] { -1, 1 })
                            {
                                if (rnd.NextDouble() < 0.35) continue;
                                var p = a + dir * s + n * side * (RoadHalf + 0.2f + (float)rnd.NextDouble() * 0.6f);
                                if (!InField(new Vector3(p.x, 0, p.y)) || RoadDistance(p, newPts, out _, out _, out _) < 0.05f) continue;
                                var go = (GameObject)PrefabUtility.InstantiatePrefab(kinds[rnd.Next(kinds.Count)], edge.transform);
                                go.transform.position = new Vector3(p.x, py0, p.y);
                                go.transform.rotation = Quaternion.Euler(0, (float)rnd.NextDouble() * 360f, 0);
                                go.transform.localScale = scale;
                                pebblesIn++;
                            }
                    }
            }
            var details = GameObject.Find("FieldDetails"); int detOut = 0, detIn = 0;
            if (details != null)
            {
                var all = Enumerable.Range(0, details.transform.childCount).Select(i => details.transform.GetChild(i).gameObject).ToList();
                var kinds = all.Select(o => PrefabUtility.GetCorrespondingObjectFromSource(o)).Where(p => p != null).Distinct().ToList();
                foreach (var o in all.Where(o => RoadDistance(new Vector2(o.transform.position.x, o.transform.position.z), newPts, out _, out _, out _) < 0.6f).ToList())
                { UnityEngine.Object.DestroyImmediate(o); detOut++; }
                all = all.Where(o => o != null).ToList();
                // the old road becomes field: give it about the same density of details as the rest of the field
                float density = all.Count / Mathf.Max(1f, g.size.x * g.size.y * g.cell * g.cell * 0.75f);
                for (int c = 0; c < g.size.x; c++) for (int r = 0; r < g.size.y; r++)
                {
                    var cc = CellCenter(g, c, r);
                    if (RoadDistance(cc, oldPts, out _, out _, out _) > 0.01f || RoadDistance(cc, newPts, out _, out _, out _) < 0.01f) continue;
                    int k = Mathf.RoundToInt(density * g.cell * g.cell + (float)rnd.NextDouble() - 0.5f);
                    for (int i = 0; i < k && kinds.Count > 0; i++)
                    {
                        var src0 = all[rnd.Next(all.Count)];
                        var p = cc + new Vector2((float)rnd.NextDouble() - 0.5f, (float)rnd.NextDouble() - 0.5f) * (g.cell - 1f);
                        var go = (GameObject)PrefabUtility.InstantiatePrefab(PrefabUtility.GetCorrespondingObjectFromSource(src0) ?? kinds[0], details.transform);
                        go.transform.position = new Vector3(p.x, src0 != null ? src0.transform.position.y : 0f, p.y);
                        go.transform.rotation = Quaternion.Euler(0, (float)rnd.NextDouble() * 360f, 0);
                        go.transform.localScale = src0 != null ? src0.transform.localScale : Vector3.one;
                        detIn++;
                    }
                }
            }
            log.Add($"decor: {pebblesOut} edge pebbles removed, {pebblesIn} placed along the new road; {detOut} field details removed from the road, {detIn} added on the old road");

            EditorSceneManager.MarkSceneDirty(scene); EditorSceneManager.SaveScene(scene);
            AssetDatabase.SaveAssets();
            Finish(outPath, "{\"ok\":true,\"log\":[" + string.Join(",", log.Select(Q)) + "],\"level\":" + LevelJson() + "}", 0);
        }
        catch (Exception e) { Finish(outPath, "{\"ok\":false,\"error\":" + Q(e.Message) + ",\"log\":[" + string.Join(",", log.Select(Q)) + "]}", 1); }
    }

    // ---------- LevelPreview: the build field from straight above, with the road line drawn on top ----------
    public static void LevelPreview()
    {
        string outPath = Arg("-bridgeOut");
        try
        {
            string png = Arg("-previewOut");
            EditorSceneManager.OpenScene(MainScene);
            var g = ReadGrid(); var pts = PathPoints();
            var center = g.origin + new Vector2(g.size.x, g.size.y) * g.cell / 2f;
            float halfH = g.size.y * g.cell / 2f + 6f, aspect = (g.size.x * g.cell + 12f) / (2 * halfH);
            int h = 560, w = Mathf.RoundToInt(h * aspect);
            var cam = new GameObject("TopCam").AddComponent<Camera>();
            cam.orthographic = true; cam.orthographicSize = halfH; cam.aspect = aspect;
            cam.transform.position = new Vector3(center.x, 80f, center.y);
            cam.transform.rotation = Quaternion.Euler(90f, 0f, 0f);
            cam.nearClipPlane = 1f; cam.farClipPlane = 200f;
            cam.clearFlags = CameraClearFlags.SolidColor; cam.backgroundColor = Color.black;
            var rt = new RenderTexture(w, h, 24, RenderTextureFormat.ARGB32) { antiAliasing = 4 };
            cam.targetTexture = rt; cam.Render();
            RenderTexture.active = rt;
            var tex = new Texture2D(w, h, TextureFormat.RGB24, false);
            tex.ReadPixels(new Rect(0, 0, w, h), 0, 0);
            RenderTexture.active = null;
            // overlay: the walking line (orange) and the grid border (white), so the reader sees the route at a glance
            Vector2Int ToPx(Vector2 p) { var v = cam.WorldToViewportPoint(new Vector3(p.x, 0, p.y)); return new Vector2Int((int)(v.x * w), (int)(v.y * h)); }
            void Line(Vector2 a, Vector2 b, Color c, int thick)
            {
                var pa = ToPx(a); var pb = ToPx(b); int n = Mathf.Max(Mathf.Abs(pb.x - pa.x), Mathf.Abs(pb.y - pa.y)) + 1;
                for (int i = 0; i <= n; i++)
                {
                    int x = Mathf.RoundToInt(Mathf.Lerp(pa.x, pb.x, i / (float)n)), y = Mathf.RoundToInt(Mathf.Lerp(pa.y, pb.y, i / (float)n));
                    for (int dx = -thick; dx <= thick; dx++) for (int dy = -thick; dy <= thick; dy++)
                        if (x + dx >= 0 && x + dx < w && y + dy >= 0 && y + dy < h) tex.SetPixel(x + dx, y + dy, c);
                }
            }
            var fmin = g.origin; var fmax = g.origin + new Vector2(g.size.x, g.size.y) * g.cell;
            Color white = new Color(1, 1, 1, 1);
            Line(fmin, new Vector2(fmax.x, fmin.y), white, 0); Line(new Vector2(fmax.x, fmin.y), fmax, white, 0);
            Line(fmax, new Vector2(fmin.x, fmax.y), white, 0); Line(new Vector2(fmin.x, fmax.y), fmin, white, 0);
            for (int i = 0; i + 1 < pts.Count; i++) Line(pts[i], pts[i + 1], new Color(1f, 0.45f, 0.1f), 1);
            tex.Apply();
            File.WriteAllBytes(png, tex.EncodeToPNG());
            Finish(outPath, "{\"ok\":true,\"png\":" + Q(png) + ",\"level\":" + LevelJson() + "}", 0);
        }
        catch (Exception e) { Finish(outPath, "{\"ok\":false,\"error\":" + Q(e.Message) + "}", 1); }
    }
}
