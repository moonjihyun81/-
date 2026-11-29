#!/usr/bin/env python3
"""영상 스타일 재기: 1초 간격 그림, 장면 전환 시각, 화면 색 비율을 잰다.

사용법:
  python3 measure_style.py <영상파일> --out <폴더> [--scene 0.3] [--fps 1]

결과(<폴더> 안):
  frames/f_0001.jpg ...   1초 간격 그림 (클로드가 직접 본다)
  contact_sheet.jpg       그림을 한 장에 모은 판 (전체 흐름 한눈에)
  measure.json            잰 값 전부 (화면 크기·길이·컷·색 비율)
"""
import argparse
import json
import math
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

try:
    from PIL import Image
except ImportError:
    sys.exit("Pillow가 필요합니다: pip install pillow")


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def probe(video):
    r = run(["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height,r_frame_rate:format=duration",
             "-of", "json", video])
    if r.returncode != 0:
        sys.exit("ffprobe 실패: " + r.stderr.strip())
    d = json.loads(r.stdout)
    s = d["streams"][0]
    num, den = s["r_frame_rate"].split("/")
    w, h = int(s["width"]), int(s["height"])
    g = math.gcd(w, h)
    return {
        "width": w, "height": h,
        "aspect": f"{w // g}:{h // g}",
        "fps": round(int(num) / int(den), 2) if int(den) else None,
        "duration_sec": round(float(d["format"]["duration"]), 2),
    }


def extract_frames(video, out, fps):
    fdir = out / "frames"
    fdir.mkdir(parents=True, exist_ok=True)
    for old in fdir.glob("f_*.jpg"):
        old.unlink()
    r = run(["ffmpeg", "-v", "error", "-y", "-i", video,
             "-vf", f"fps={fps},scale='min(720,iw)':-2", "-q:v", "3",
             str(fdir / "f_%04d.jpg")])
    if r.returncode != 0:
        sys.exit("그림 뽑기 실패: " + r.stderr.strip())
    return sorted(fdir.glob("f_*.jpg"))


def scene_changes(video, threshold):
    r = run(["ffmpeg", "-hide_banner", "-i", video,
             "-vf", f"select='gt(scene,{threshold})',showinfo",
             "-an", "-f", "null", "-"])
    times = [round(float(t), 2) for t in re.findall(r"pts_time:([0-9.]+)", r.stderr)]
    return times


def cut_stats(changes, duration):
    edges = [0.0] + changes + [duration]
    cuts = [round(b - a, 2) for a, b in zip(edges, edges[1:]) if b - a > 0.05]
    if not cuts:
        return {}
    srt = sorted(cuts)
    return {
        "cut_count": len(cuts),
        "avg_cut_sec": round(sum(cuts) / len(cuts), 2),
        "median_cut_sec": srt[len(srt) // 2],
        "shortest_sec": srt[0],
        "longest_sec": srt[-1],
        "cuts_sec": cuts,
    }


def to_hex(rgb):
    return "#{:02X}{:02X}{:02X}".format(*rgb)


def bucket(rgb, step=24):
    # 비슷한 색끼리 묶는다 (step 단위로 반올림)
    return tuple(min(255, int(round(c / step) * step)) for c in rgb)


def pixels(im):
    f = getattr(im, "get_flattened_data", None)
    return list(f() if f else im.getdata())


def mean_hex(sums, k):
    return to_hex(tuple(int(round(v / k)) for v in sums))


def color_stats(frames):
    total = Counter()
    edge = Counter()
    sums = {}
    lum = []
    sat_px = 0
    n_px = 0
    for f in frames:
        im = Image.open(f).convert("RGB")
        im.thumbnail((160, 160))
        w, h = im.size
        px = pixels(im)
        for i, p in enumerate(px):
            b = bucket(p)
            total[b] += 1
            sm = sums.setdefault(b, [0, 0, 0])
            sm[0] += p[0]; sm[1] += p[1]; sm[2] += p[2]
            x, y = i % w, i // w
            if x < 3 or y < 3 or x >= w - 3 or y >= h - 3:
                edge[b] += 1
            mx, mn = max(p), min(p)
            if mx > 0 and (mx - mn) / mx > 0.45 and mx > 80:
                sat_px += 1
        n_px += len(px)
        g = im.convert("L")
        lum.append(sum(pixels(g)) / (w * h))
    if not n_px:
        return {}
    top = [{"hex": mean_hex(sums[c], k), "ratio_pct": round(k * 100 / n_px, 1)}
           for c, k in total.most_common(10)]
    e_n = sum(edge.values()) or 1
    bg = [{"hex": mean_hex(sums[c], total[c]), "ratio_pct": round(k * 100 / e_n, 1)}
          for c, k in edge.most_common(3)]
    avg_l = sum(lum) / len(lum)
    return {
        "top_colors": top,
        "edge_colors_likely_background": bg,
        "avg_brightness_0_255": round(avg_l, 1),
        "tone": "어두운 판" if avg_l < 85 else ("밝은 판" if avg_l > 170 else "중간 밝기"),
        "saturated_pixel_pct": round(sat_px * 100 / n_px, 1),
        "brightness_per_second": [round(v) for v in lum],
    }


def contact_sheet(frames, out, cols=6, max_frames=60):
    if not frames:
        return None
    step = max(1, math.ceil(len(frames) / max_frames))
    pick = frames[::step]
    thumbs = []
    for f in pick:
        im = Image.open(f).convert("RGB")
        im.thumbnail((240, 240))
        thumbs.append(im)
    tw = max(t.width for t in thumbs)
    th = max(t.height for t in thumbs)
    rows = math.ceil(len(thumbs) / cols)
    sheet = Image.new("RGB", (cols * tw, rows * th), (20, 20, 20))
    for i, t in enumerate(thumbs):
        sheet.paste(t, ((i % cols) * tw, (i // cols) * th))
    p = out / "contact_sheet.jpg"
    sheet.save(p, quality=85)
    return {"path": str(p), "every_n_seconds": step, "count": len(thumbs)}


def main():
    ap = argparse.ArgumentParser(description="영상 스타일 재기")
    ap.add_argument("video")
    ap.add_argument("--out", required=True)
    ap.add_argument("--scene", type=float, default=0.3, help="장면 전환 민감도 (낮을수록 많이 잡음)")
    ap.add_argument("--fps", type=float, default=1.0, help="초당 그림 수 (기본 1)")
    a = ap.parse_args()

    video = a.video
    if not Path(video).is_file():
        sys.exit(f"영상 파일이 없습니다: {video}")
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)

    info = probe(video)
    frames = extract_frames(video, out, a.fps)
    changes = scene_changes(video, a.scene)
    result = {
        "source": Path(video).name,
        "video": info,
        "frames": {"dir": str(out / "frames"), "count": len(frames), "fps": a.fps},
        "scene_changes_sec": changes,
        "cuts": cut_stats(changes, info["duration_sec"]),
        "colors": color_stats(frames),
        "contact_sheet": contact_sheet(frames, out),
        "note": "숫자는 잰 값이다. 글꼴·강조색·모션 방식은 그림을 직접 보고 판단할 것.",
    }
    (out / "measure.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    c = result["cuts"]
    print(f"완료: {out}/measure.json")
    print(f"  화면 {info['width']}x{info['height']} ({info['aspect']}), 길이 {info['duration_sec']}초")
    print(f"  그림 {len(frames)}장, 장면 전환 {len(changes)}번, 평균 컷 {c.get('avg_cut_sec', '-')}초")
    if result["colors"]:
        print("  바탕(가장자리) 색:", ", ".join(x["hex"] for x in result["colors"]["edge_colors_likely_background"]))


if __name__ == "__main__":
    main()
