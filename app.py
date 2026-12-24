"""WASH. Local Flask server: a queue of files to clean or to copy with edits."""
import atexit
import os
import queue
import shutil
import subprocess
import tempfile
import threading
import uuid

from flask import Flask, abort, jsonify, render_template, request

from wash import core

OUTPUT_DIR = os.path.expanduser("~/Downloads/WASH")
UPLOAD_DIR = tempfile.mkdtemp(prefix="wash_up_")
atexit.register(shutil.rmtree, UPLOAD_DIR, ignore_errors=True)
LANG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lang.txt")

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 8 * 1024**3
jobs: dict[str, dict] = {}
order: list[str] = []
q: "queue.Queue[str]" = queue.Queue()


@app.before_request
def _only_this_page():
    """Other websites open in the browser must not be able to talk to this server."""
    host = request.host.rsplit(":", 1)[0]
    origin = request.headers.get("Origin")
    if host not in ("127.0.0.1", "localhost") or (origin and origin != f"http://{request.host}"):
        abort(403)


def _lang() -> str:
    try:
        with open(LANG_FILE) as f:
            return f.read().strip()
    except OSError:
        p = subprocess.run(["defaults", "read", "-g", "AppleLanguages"], capture_output=True, text=True)
        first = p.stdout.replace("(", " ").replace('"', " ").split()
        return "ru" if first and first[0].startswith("ru") else "en"


def _worker():
    """One file at a time: ffmpeg already uses every core."""
    while True:
        jid = q.get()
        job = jobs[jid]
        job["status"] = "working"
        try:
            if job["mode"] == "check":
                job["report"] = core.check(job["src"])
            else:
                res = core.process(job["src"], job["level"], OUTPUT_DIR, job["copies"], job["mirror"], **job["version"])
                job["results"] = [r.as_dict() for r in res]
            job["status"] = "done"
        except Exception as e:
            job["status"] = "error"
            job["error"] = str(e).strip().splitlines()[-1] if str(e).strip() else e.__class__.__name__
        finally:
            shutil.rmtree(os.path.dirname(job["src"]), ignore_errors=True)


threading.Thread(target=_worker, daemon=True).start()


@app.route("/")
def index():
    return render_template("index.html", lang=_lang(), output_dir=OUTPUT_DIR.replace(os.path.expanduser("~"), "~"))


@app.route("/api/lang", methods=["POST"])
def api_lang():
    with open(LANG_FILE, "w") as f:
        f.write("ru" if request.get_json().get("lang") == "ru" else "en")
    return jsonify({"ok": True})


@app.route("/api/process", methods=["POST"])
def api_process():
    mode = request.form.get("mode", "clean")
    level = int(request.form.get("level", 1))
    copies = int(request.form.get("copies", 1))
    mirror = request.form.get("mirror") == "1"
    version = {}
    if level == 4:
        try:
            start = float((request.form.get("start") or "0").replace(",", "."))
        except ValueError:
            start = -1.0  # core refuses it and names the reason
        version = {"texts": request.form.get("texts", "").splitlines(), "start": start,
                   "mute": request.form.get("mute") == "1"}
    created = []
    for f in request.files.getlist("files"):
        name = os.path.basename(f.filename or "file")
        jid = uuid.uuid4().hex[:8]
        d = os.path.join(UPLOAD_DIR, jid)
        os.makedirs(d)
        src = os.path.join(d, name)
        f.save(src)
        jobs[jid] = {"id": jid, "name": name, "src": src, "mode": mode, "level": level,
                     "copies": copies, "mirror": mirror, "version": version, "status": "queued",
                     "results": [], "report": None, "error": None}
        try:
            core.kind_of(src)
        except ValueError as e:
            jobs[jid].update(status="error", error=str(e))
            shutil.rmtree(d, ignore_errors=True)
        else:
            q.put(jid)
        order.append(jid)
        created.append(jid)
    return jsonify({"jobs": created})


@app.route("/api/jobs")
def api_jobs():
    keys = ("id", "name", "mode", "level", "copies", "status", "results", "report", "error")
    return jsonify([{k: jobs[j][k] for k in keys} for j in reversed(order)])


@app.route("/api/reveal", methods=["POST"])
def api_reveal():
    path = (request.get_json(force=True) or {}).get("path") or ""
    real = os.path.realpath(path)
    if path and real.startswith(os.path.realpath(OUTPUT_DIR) + os.sep) and os.path.exists(real):
        subprocess.run(["open", "-R", real], check=False)
    else:
        os.makedirs(OUTPUT_DIR, exist_ok=True)
        subprocess.run(["open", OUTPUT_DIR], check=False)
    return jsonify({"ok": True})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8960))
    print(f"\n  WASH. is running at http://127.0.0.1:{port}\n")
    app.run(host="127.0.0.1", port=port, threaded=True)
