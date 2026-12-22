"""Build a short demo video (MP4 + GIF) from an eval run, without screen recording:
HTML slides and the real trace/report pages are rendered by headless Chrome, then
ffmpeg animates them (scrolling through the trace, game screenshots, the eval table).

  python scripts/make_video.py runs/<eval_id> poison_tower docs [runs/<art eval>]
"""
from __future__ import annotations

import html
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
W, H, FPS = 1280, 720, 30


def shot(url: str, out: Path, height: int = H):
    subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--mute-audio",
                    f"--window-size={W},{height}", f"--screenshot={out}", url],
                   check=True, capture_output=True)


def slide(title: str, body: str, out: Path, tmp: Path):
    page = tmp / (out.stem + ".html")
    page.write_text(f"""<!doctype html><meta charset=utf-8><style>
body{{margin:0;width:{W}px;height:{H}px;background:#1d2330;color:#fff;font:28px/1.4 -apple-system,Helvetica,sans-serif;
display:flex;flex-direction:column;justify-content:center;padding:0 90px;box-sizing:border-box}}
h1{{font-size:52px;margin:0 0 24px}}p{{margin:8px 0;color:#c9cfdc}}b{{color:#ffd166}}code{{font-size:24px;color:#9be7c4}}
</style><h1>{title}</h1>{body}""")
    shot(page.as_uri(), out)


def clip_still(img: Path, out: Path, seconds: float):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-loop", "1", "-i", str(img), "-t", str(seconds),
                    "-vf", f"scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color=0x1d2330,"
                    f"fade=t=in:st=0:d=0.4,fade=t=out:st={seconds - 0.4}:d=0.4,format=yuv420p",
                    "-r", str(FPS), "-threads", "10", str(out)], check=True)


def clip_scroll(img: Path, out: Path, seconds: float):
    """Scroll down a tall screenshot."""
    h = int(subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "stream=height",
                            "-of", "csv=p=0", str(img)], capture_output=True, text=True).stdout)
    travel = max(0, h - H)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-loop", "1", "-i", str(img), "-t", str(seconds),
                    "-vf", f"crop={W}:{H}:0:'min({travel},max(0,(t-1)/({seconds}-2))*{travel})',"
                    f"fade=t=in:st=0:d=0.4,fade=t=out:st={seconds - 0.4}:d=0.4,format=yuv420p",
                    "-r", str(FPS), "-threads", "10", str(out)], check=True)


def art_slides(art: Path, tmp: Path) -> list:
    """The artist's texture next to the render of the re-skinned tower, plus the grader's checks."""
    res = json.loads((art / "results.json").read_text())
    row = res["rows"][0]
    sd = art / row["task"] / "shots"
    files = sorted(x for x in sd.glob("*") if x.suffix in (".png", ".jpg")) if sd.exists() else []
    textures = [x for x in files if x.name.startswith("art-")]
    previews = [x for x in files if "preview-" in x.name]
    if not textures or not previews:
        return []
    imgs = (f"<div style='display:flex;gap:30px;align-items:center'><figure style='margin:0'><img src='{textures[-1].as_uri()}' "
            f"style='width:420px;border-radius:10px'><figcaption>текстура (FLUX.2 klein, локально)</figcaption></figure>"
            f"<figure style='margin:0'><img src='{previews[-1].as_uri()}' style='width:420px;border-radius:10px'>"
            f"<figcaption>вежа Fire LV1 з новим матеріалом</figcaption></figure></div>")
    slide("Художник", "<style>figcaption{font-size:20px;color:#c9cfdc;margin-top:8px}</style>"
          "<p style='font-size:24px'>Задача: «вогняна вежа має виглядати як лава». Художник пише промпт, малює, "
          "дивиться, вдягає матеріал на корпус.</p>" + imgs, tmp / "art1.png", tmp)
    checks = "".join(f"<p style='font-size:22px;margin:4px 0'>{'✅' if c['passed'] else '❌'} {html.escape(c['check'])}</p>"
                     for c in row["checks"])
    slide("Перевірка картинки", checks + f"<p style='font-size:22px'>Haiku 5.5 на всіх ролях · ${row['cost_usd']:.2f} · "
          f"{row['seconds'] / 60:.1f} хв · спроб: {row['attempts']}</p>", tmp / "art2.png", tmp)
    return [("still", tmp / "art1.png", 7), ("still", tmp / "art2.png", 6)]


def queue_memory_slides(tmp: Path) -> list:
    root = Path(__file__).resolve().parents[1]
    out = []
    status = root / "reports" / "queue_demo" / "status.txt"
    if status.exists():
        slide("Черга задач", "<p style='font-size:24px'>SQLite, 2 воркери, у кожного своя APFS-копія Unity-проєкту. "
              "Невдала спроба на Haiku повторюється на Sonnet. Живий прогін: дві задачі одночасно, обидві "
              "прийняті з першої спроби і пройшли незалежну перевірку.</p>"
              f"<pre style='font-size:17px;color:#9be7c4;line-height:1.35'>{html.escape(status.read_text())}</pre>",
              tmp / "q1.png", tmp)
        out.append(("still", tmp / "q1.png", 7))
    mem = root / "reports" / "memory_eval.json"
    if mem.exists():
        m = json.loads(mem.read_text())
        rows = "".join(f"<tr><td>{html.escape(x['query'])}</td><td>{'✅' if x['rank'] == 1 else '❌'}</td></tr>"
                       for x in m["bge"]["rows"][:5])
        slide("Пам'ять агентів", "<p style='font-size:24px'>Минулі задачі і код гри в SQLite. Перед планом "
              "планувальник отримує схожі задачі: що спрацювало, на що скаржився QA.</p>"
              f"<p>Запит іншими словами → потрібна задача першою: <b>bge-small {m['bge']['top1']}/{m['bge']['queries']}</b>, "
              f"збіг слів {m['hash']['top1']}/{m['hash']['queries']}</p>"
              "<style>table{font-size:20px;border-collapse:collapse}td{padding:4px 14px;border-bottom:1px solid #3a4356}</style>"
              f"<table>{rows}</table>", tmp / "m1.png", tmp)
        out.append(("still", tmp / "m1.png", 7))
    return out


def more_slides(ev: Path, tmp: Path) -> list:
    """3D tower, level designer and playground, from the final eval run and docs/."""
    root = Path(__file__).resolve().parents[1]
    out = []
    style = "<style>figcaption{font-size:20px;color:#c9cfdc;margin-top:8px}img{border-radius:10px}</style>"
    sd = ev / "crystal_tower" / "shots"
    prev = sorted(x for x in sd.glob("*preview-*") if x.suffix in (".png", ".jpg")) if sd.exists() else []
    if prev:
        slide("3D-модель", style + "<p style='font-size:24px'>Задача: нова вежа «Crystal» з власною 3D-моделлю. "
              "Художник малює концепт, Hunyuan3D-2mini у локальному ComfyUI робить з нього модель, агент ставить її "
              "в префаб і ховає стару істоту.</p>"
              f"<img src='{prev[-1].as_uri()}' style='height:420px'>", tmp / "x1.png", tmp)
        out.append(("still", tmp / "x1.png", 6))
    top, game = root / "docs" / "level_longer_road_top.jpg", root / "docs" / "level_longer_road_game.jpg"
    if top.exists() and game.exists():
        slide("Левел-дизайнер", style + "<p style='font-size:24px'>«Зроби дорогу на 50% довшою». Агент перебудовує "
              "шлях ворогів, перефарбовує землю і перевіряє, що сильний бот усе ще виграє.</p>"
              "<div style='display:flex;gap:24px'>"
              f"<figure style='margin:0'><img src='{top.as_uri()}' style='height:330px'><figcaption>вид згори</figcaption></figure>"
              f"<figure style='margin:0'><img src='{game.as_uri()}' style='height:330px'><figcaption>у грі</figcaption></figure></div>",
              tmp / "x2.png", tmp)
        out.append(("still", tmp / "x2.png", 6))
    pg = root / "docs" / "playground.jpg"
    if pg.exists():
        slide("Playground", style + "<p style='font-size:24px'>Сторінка в браузері: пишеш задачу, бачиш кожен крок "
              "агентів, витрати і скриншоти, можна відкотити зміни.</p>"
              f"<img src='{pg.as_uri()}' style='height:430px'>", tmp / "x3.png", tmp)
        out.append(("still", tmp / "x3.png", 6))
    return out


def main(eval_dir: str, task: str, out_dir: str, art_dir: str | None = None):
    ev, out = Path(eval_dir).resolve(), Path(out_dir).resolve()
    tmp = out / "_frames"
    tmp.mkdir(parents=True, exist_ok=True)
    res = json.loads((ev / "results.json").read_text())
    s = res["summary"]
    row = next(r for r in res["rows"] if r["task"] == task)
    prompt = json.loads((ev / task / "trace.jsonl").read_text().splitlines()[0])["task_text"]
    clips = []

    slide("TDAgents", "<p>Команда ШІ-агентів сама змінює Unity-гру Tower Defence</p>"
          "<p><b>Claude Agent SDK</b> + власні <b>MCP-сервери</b> · художник на локальній FLUX.2 · QA з плейтестом"
          " · 3D через Hunyuan3D · балансувальник · левел-дизайнер · маршрутизатор моделей · черга на подіях"
          " · пам'ять · eval на 16 задачах</p>",
          tmp / "s1.png", tmp)
    clips.append(("still", tmp / "s1.png", 4))
    slide("Задача", f"<p><code>{html.escape(prompt)}</code></p><p>Планувальник → програміст → QA. "
          "QA збирає гру, бот грає, агент дивиться скриншоти.</p>", tmp / "s2.png", tmp)
    clips.append(("still", tmp / "s2.png", 6))
    shot((ev / task / "trace.html").as_uri(), tmp / "trace.png", height=4200)
    clips.append(("scroll", tmp / "trace.png", 14))
    sd = ev / task / "shots"
    shots = sorted(x for x in sd.glob("*") if x.suffix in (".png", ".jpg")) if sd.exists() else []
    # the bot's view mid-game (t90) and the end screen (final)
    picked = [x for k in ("t90", "final") for x in shots if x.stem.endswith(k)] or shots[-2:]
    for p in picked:
        clips.append(("still", p, 4))
    checks = "".join(f"<p>{'✅' if c['passed'] else '❌'} {html.escape(c['check'])}</p>" for c in row["checks"])
    slide("Незалежна перевірка", checks, tmp / "s3.png", tmp)
    clips.append(("still", tmp / "s3.png", 5))
    shot((ev / "index.html").as_uri(), tmp / "eval.png")
    clips.append(("still", tmp / "eval.png", 7))
    model = s["models"]["coder"].removeprefix("claude-").replace("-5-5", " 5.5").replace("-5-6", " 5.6").title()
    slide(f"Підсумок eval · {model}", f"<p><b>{s['passed']} з {s['tasks']}</b> задач розв'язано, {s['first_try']} з першої спроби</p>"
          f"<p>${s['cost_per_task_usd']} і ~{s['median_minutes']} хв на задачу (медіана)</p>"
          f"<p>Вердикт QA збігся з незалежною перевіркою у {s['qa_agreement'] * 100:.0f}% задач</p>",
          tmp / "s4.png", tmp)
    clips.append(("still", tmp / "s4.png", 5))
    others = []  # other finished evals next to this one (same eval, another model) -> comparison slide
    for d in sorted(ev.parent.iterdir()):
        if (d / "results.json").exists() and d.name.endswith("-final"):
            others.append(json.loads((d / "results.json").read_text())["summary"])
    if len(others) > 1:
        def name(o):
            return "Маршрутизатор" if o.get("router") else o["models"]["coder"].removeprefix("claude-").replace("-5-5", " 5.5").replace("-5-6", " 5.6").title()
        order = {"Opus 5.6": 0, "Opus 5.5": 1, "Sonnet 5.6": 2, "Sonnet 5.5": 3, "Haiku 5.5": 4}
        others.sort(key=lambda x: order.get(name(x), 9))
        rows = "".join(
            f"<tr><td>{html.escape(name(o))}</td>"
            f"<td>{o['passed']}/{o['tasks']}</td><td>{o['first_try']}/{o['tasks']}</td>"
            f"<td>${o['cost_per_task_usd']:.3f}</td><td>{o['median_minutes']} хв</td>"
            f"<td>{o['qa_false_accepts']}</td></tr>" for o in others)
        slide("Моделі на тому самому eval",
              "<style>table{border-collapse:collapse;font-size:30px}td,th{padding:10px 26px;text-align:left;"
              "border-bottom:1px solid #3a4356}th{color:#ffd166;font-size:22px;font-weight:600}</style>"
              "<table><tr><th>модель</th><th>розв'язано</th><th>з 1-ї спроби</th><th>$ / задача</th>"
              f"<th>медіана</th><th>хибні «так» QA</th></tr>{rows}</table>"
              "<p style='font-size:22px;margin-top:28px'>16 задач, з них 8 важких: баги без підказки, приховані тести, "
              "3D, баланс, рівень, суперечлива вимога. Маршрутизатор сам обирає модель для кожної ролі.</p>",
              tmp / "s5.png", tmp)
        clips.append(("still", tmp / "s5.png", 6))

    if art_dir:
        clips += art_slides(Path(art_dir).resolve(), tmp)
    clips += more_slides(ev, tmp)
    clips += queue_memory_slides(tmp)

    parts = [tmp / f"c{i:02d}.mp4" for i in range(len(clips))]
    with ThreadPoolExecutor(10) as ex:  # one ffmpeg per clip, all cores busy
        list(ex.map(lambda a: (clip_scroll if a[0][0] == "scroll" else clip_still)(a[0][1], a[1], a[0][2]),
                    zip(clips, parts)))
    lst = tmp / "list.txt"
    lst.write_text("".join(f"file '{p}'\n" for p in parts))
    mp4 = out / "demo.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
                    "-c:v", "libx264", "-crf", "22", "-threads", "10", "-movflags", "+faststart", str(mp4)], check=True)
    gif = out / "demo.gif"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(mp4), "-vf",
                    "fps=5,scale=720:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=96:stats_mode=diff[p];[b][p]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle",
                    "-threads", "10", str(gif)], check=True)
    print(mp4, gif)


if __name__ == "__main__":
    main(*sys.argv[1:5])
