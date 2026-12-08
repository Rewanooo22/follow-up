"""One-time download of the pinned embedding model. Needs internet ONCE; the app never calls the network afterwards."""
import os, sys, urllib.request, json
lock = json.load(open(os.path.join(os.path.dirname(__file__), "..", "models.lock.json")))["embedding"]
out = os.path.join(os.path.dirname(__file__), "..", "models", "multilingual-e5-small"); os.makedirs(out, exist_ok=True)
for f in lock["files"]:
    dst = os.path.join(out, os.path.basename(f))
    if os.path.exists(dst): continue
    print("downloading", f)
    urllib.request.urlretrieve(f"https://huggingface.co/{lock['repo']}/resolve/{lock['revision']}/{f}", dst)
print("done ->", out)
