"""Arabic OCR probe. Renders SYNTHETIC Arabic/mixed text (first body lines of dataset emails) to images, runs the LOCAL tesseract (ara+eng, tessdata_fast),
and measures character error rate (CER) against the known text. Variants: clean, noisy (blur+rotation+JPEG). Not real scans. Needs tesseract + ara.traineddata."""
import json, os, random, re, subprocess, sys, tempfile, time, unicodedata
from PIL import Image, ImageDraw, ImageFont, ImageFilter
TESS = os.path.expanduser(os.environ.get("TESSDIR","~/tessdata")); FONTS = {"naskh": "/tmp/ocr/NotoNaskh.ttf", "sans": "/usr/share/fonts/truetype/noto/NotoSansArabic-Regular.ttf"}
def norm(s):
    s = unicodedata.normalize("NFKC", s); s = re.sub(r"[\u064B-\u0652\u0640]", "", s); return re.sub(r"\s+", "", s)
def lev(a, b):
    p = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        c = [i]
        for j, y in enumerate(b, 1): c.append(min(p[j] + 1, c[-1] + 1, p[j - 1] + (x != y)))
        p = c
    return p[-1]
lines = []
for l in open(os.path.join(os.path.dirname(__file__), "dataset.jsonl")):
    c = json.loads(l)
    if c["language"] in ("ar", "mixed"):
        t = c["thread"][-1]["body"].split("\n")
        t = [x.strip() for x in t if len(x.strip()) > 25]
        if t: lines.append(t[0][:90])
random.seed(7); random.shuffle(lines); lines = lines[:24]
res = {}
for fname, fp in FONTS.items():
    if not os.path.exists(fp): continue
    font = ImageFont.truetype(fp, 34, layout_engine=ImageFont.Layout.RAQM)
    for variant in ("clean", "noisy"):
        err = tot = aerr = atot = 0; ms = []; tok_n = tok_ok = 0
        for i, t in enumerate(lines):
            img = Image.new("L", (1500, 90), 255); d = ImageDraw.Draw(img)
            d.text((1460, 20), t, font=font, fill=0, anchor="ra", direction="rtl", language="ar")
            if variant == "noisy":
                img = img.rotate(random.uniform(-1.5, 1.5), fillcolor=255).filter(ImageFilter.GaussianBlur(1.1))
                px = img.load()
                for _ in range(2500): px[random.randrange(1500), random.randrange(90)] = random.randrange(0, 255)
            f = tempfile.mktemp(suffix=".png"); img.save(f)
            t0 = time.perf_counter()
            out = subprocess.run(["tesseract", f, "-", "-l", "ara+eng", "--tessdata-dir", TESS, "--psm", "7"], capture_output=True, text=True).stdout
            ms.append((time.perf_counter() - t0) * 1000); os.remove(f)
            a, b = norm(t), norm(out); err += lev(a, b); tot += len(a)
            ar = lambda x: re.sub(r"[^\u0621-\u064A]", "", x); aa, bb = ar(t), ar(out); aerr += lev(aa, bb); atot += len(aa)
            for tok in re.findall(r"[A-Za-z0-9\u0660-\u0669][A-Za-z0-9\u0660-\u0669\-/.,]*[A-Za-z0-9\u0660-\u0669]|[A-Za-z0-9\u0660-\u0669]", t):
                tok_n += 1; tok_ok += norm(tok) in norm(out)
        res[f"{fname}/{variant}"] = {"lines": len(lines), "CER_all": round(err / tot, 3), "CER_arabic_letters_only": round(aerr / max(1, atot), 3), "latin_digit_tokens_recovered": f"{tok_ok}/{tok_n}", "ms_per_line": round(sum(ms) / len(ms))}
print(json.dumps(res, indent=1))
