"""Verify Step 6 production evidence from the workbench database and files (no GPU).

Use --capture with --first while a four-shot job is partially complete, then
--compare before.json after resuming that job. In the default mode pass --first,
--retake and --exports (the three files downloaded by the workbench client).
This verifier checks production artifacts. Network isolation and process
termination/restart must be observed separately by the acceptance runner.
"""
import argparse
import array
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
import subprocess
import time


BENCHMARK = Path(__file__).resolve().parents[1] / "benchmark"
MANIFEST = {"ming": "first-frame-models/ming", "h3-image": "first-frame-models/h3-image",
            "h3": "h3-retest"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def inside(root, relative):
    path = (root / relative).resolve()
    require(path.is_relative_to(root.resolve()), f"Outside expected directory: {path}")
    return path


def service_job(directory, stage, model, runtime):
    job = load(directory / f"{stage}-job.json")
    graph = load(directory / f"{stage}-workflow.json")
    history = load(directory / f"{stage}-history.json")
    prompt_id = job["prompt_id"]
    require(job["state"] == "complete" and history["prompt"][1:3] == [prompt_id, graph]
            and history["status"]["completed"] and history["status"]["status_str"] == "success",
            f"Incomplete or mismatched service history: {directory}")
    output = job["server_output"]
    require(output["type"] == "output" and any(
        all(item.get(k) == output[k] for k in ("filename", "subfolder", "type"))
        for node in history["outputs"].values() for values in node.values() if isinstance(values, list)
        for item in values if isinstance(item, dict)), f"No matching service output for {prompt_id}")
    cached = {n for kind, event in history["status"]["messages"] if kind == "execution_cached"
              for n in event["nodes"]}
    samplers = {n for n, node in graph.items() if node["class_type"] in
                {"SamplerCustomAdvanced", "KSampler", "KSamplerAdvanced"}}
    require(samplers - cached, f"No uncached sampling in {prompt_id}")
    specs = load(BENCHMARK / MANIFEST[model] / "models.json")
    if model == "h3-image":
        shared = load(BENCHMARK / MANIFEST["h3"] / "models.json")
        specs.extend(x for x in shared if x["folder"] in {"text_encoders", "clip_projections"})
    wanted = {x["name"]: (x["sha256"], x["revision"]) for x in specs}
    records = runtime["weights"] if model == "h3-image" else runtime["models"]
    entries = ((r["name"], r) for r in records) if isinstance(records, list) else records.items()
    actual = {Path(name).name: (r["sha256"], r["revision"]) for name, r in entries}
    used = {Path(v).name for node in graph.values() for v in node["inputs"].values()
            if isinstance(v, str) and v.endswith(".safetensors")}
    require(used == set(wanted) and actual == wanted, f"Step 5A weights differ: {directory}")
    return prompt_id, graph


def bound_image(graph, binding, sha):
    require(binding["sha256"] == sha and sha in binding["load_image"]
            and any(n["class_type"] == "LoadImage" and n["inputs"]["image"] == binding["load_image"]
                    for n in graph.values()), "The executed workflow did not load the bound image")


def first_frame(path):
    directory = path.parent
    r = load(directory / "receipt.json")
    sha = digest(path)
    require(r["state"] == "completed", f"Incomplete image: {path}")
    if r["model"] == "MiniMax H3 pose reference":
        prompt,graph=service_job(directory,"head-turn","h3",r["runtime"])
        bound_image(graph,r["binding"],digest(inside(directory,r["input_file"])))
        clip=inside(directory,r["video"])
        index=r["extracted_frame"]
        require(r["prompt_id"]==prompt and r["output_sha256"]==sha and r["output_file"]==path.name
                and r["video_sha256"]==digest(clip) and 0<=index<r["frames"],
                "Native pose reference clip or job mismatch")
        import av
        from PIL import Image
        with av.open(str(clip)) as video:
            landed=next(frame for i,frame in enumerate(video.decode(video=0)) if i==index)
            pixels=landed.to_ndarray(format="rgb24").tobytes()
        with Image.open(path) as saved:
            require(saved.convert("RGB").tobytes()==pixels, "Selected pose differs from actual decoded frame")
        require(any(s["frame"]==index and s["state"]=="matched" for s in r["samples"]),
                "Selected frame does not match the recorded head direction")
        return {"model":"h3-pose-reference","prompt_id":prompt,"image_sha256":sha,
                "native_clip_sha256":r["video_sha256"],"frame_index":index}
    if r["model"] == "H3-cut-frame":
        production = directory.parents[1]
        video = (directory / r["source_file"]).resolve()
        require(video.is_relative_to(production.resolve()) and digest(video) == r["source_sha256"],
                "Continuity frame belongs to a different source")
        require(r["out_frame_exclusive"]-1 == r["frame_index"] and r["sha256"] == sha,
                "Continuity frame does not match the recorded cut")
        def pixels(input_path, *args):
            return subprocess.check_output(["ffmpeg","-nostdin","-v","error","-i",str(input_path),*args,
                                            "-frames:v","1","-f","rawvideo","-pix_fmt","rgb24","-"],timeout=90)
        extracted=pixels(video,"-vf",f"select=eq(n\\,{r['frame_index']})")
        crop=r.get("crop_xyxy")
        if r.get("transform") in {"registered_cut_in","continuous_state_cut_in"}:
            w,h=r["source_frame_size"]
            info=json.loads(subprocess.check_output(["ffprobe","-v","error","-select_streams","v:0",
                       "-show_entries","stream=width,height","-of","json",str(video)],timeout=45))["streams"][0]
            require([info["width"],info["height"]]==[w,h] and len(extracted)==w*h*3 and
                    hashlib.sha256(extracted).hexdigest()==r["decoded_frame_rgb_sha256"],
                    "Decoded source frame or dimensions differ before reframing")
            require(isinstance(crop,list) and len(crop)==4 and all(type(x) is int for x in crop)
                    and 0<=crop[0]<crop[2]<=w and 0<=crop[1]<crop[3]<=h
                    and (crop[2]-crop[0])*h==(crop[3]-crop[1])*w,"Invalid continuity crop")
            left,top,right,bottom=crop
            extracted=b"".join(extracted[(y*w+left)*3:(y*w+right)*3] for y in range(top,bottom))
        else:
            require(crop is None and not r.get("transform"),"Unknown continuity transform")
        require(extracted and extracted == pixels(path), "Decoded cut frame differs from selected image")
        source_job=load(video.parent/"video-job.json")
        require(source_job["state"]=="complete" and (not r.get("source_prompt_id") or
                r["source_prompt_id"]==source_job["prompt_id"]),"Continuity source job is incomplete or mismatched")
        return {"model":"h3-cut-frame","video_prompt_id":source_job["prompt_id"],
                "source_sha256":r["source_sha256"],"source_frame":r["frame_index"],"image_sha256":sha,
                "crop_xyxy":crop}
    if r["model"] == "inclusionAI/Ming-Image-0.2-Design":
        model = "ming"
        require(r["sha256"] == sha and path.name == r["image"], "Ming output mismatch")
        if derived := r.get("derivation"):
            from PIL import Image
            require(directory.name=="scene-crop" and derived.get("method")=="remove_paired_mattes_and_fit"
                    and derived.get("resample")=="LANCZOS","Unknown automatic master transform")
            parent=directory.parent
            source=inside(parent,derived["source_file"])
            original=load(parent/"receipt.json")
            require(source.parent==parent and original["state"]=="completed" and original["model"]==r["model"]
                    and source.name==original["image"] and original["prompt_id"]==r["prompt_id"]
                    and original["seed"]==r["seed"] and original["prompt"]==r["prompt"]
                    and digest(source)==original["sha256"]==derived["source_sha256"]
                    and digest(parent/"receipt.json")==derived["source_receipt_sha256"],
                    "Automatic crop differs from its original Ming job")
            active=derived["active_xyxy"]; box=derived["crop_xyxy"]
            with Image.open(source) as src, Image.open(path) as rendered:
                w,h=src.size; tw,th=rendered.size
                require([w,h]==derived["source_size"] and [tw,th]==derived["output_size"]==[r["width"],r["height"]]
                        and all(isinstance(a,list) and len(a)==4 and all(type(k) is int for k in a)
                                for a in (active,box))
                        and 0<=active[0]<=box[0]<box[2]<=active[2]<=w
                        and 0<=active[1]<=box[1]<box[3]<=active[3]<=h
                        and (box[2]-box[0])*th==(box[3]-box[1])*tw, "Invalid Ming crop geometry")
                expected=src.convert("RGB").crop(tuple(box)).resize((tw,th),Image.Resampling.LANCZOS)
                require(expected.tobytes()==rendered.convert("RGB").tobytes(),"Ming crop pixels differ")
            prompt,_=service_job(parent,"first-frame",model,original["runtime"])
            require(prompt==r["prompt_id"],"Ming prompt mismatch")
            return {"model":model,"prompt_id":prompt,"image_sha256":sha,
                    "source_image_sha256":derived["source_sha256"],"scene_crop_xyxy":box}
        prompt, _ = service_job(directory, "first-frame", model, r["runtime"])
        require(prompt == r["prompt_id"], "Ming prompt mismatch")
    else:
        model = "h3-image"
        require(r["model"] == "MiniMax-H3-Image" and r["output_sha256"] == sha
                and path.name == r["output_file"], "H3-Image output mismatch")
        attempt = next(at for at in reversed(r["attempts"]) if at.get("output"))
        prompt, graph = service_job(inside(directory, attempt["folder"]), "first-frame", model, r["runtime"])
        require(prompt == attempt["job_id"], "H3-Image prompt mismatch")
        bound_image(graph, r["binding"], digest(inside(directory, r["input_file"])))
    return {"model": model, "prompt_id": prompt, "image_sha256": sha}


def decode(path):
    def run(tool, *args):
        return subprocess.run([tool, "-v", "error", *args], check=True, capture_output=True,
                              timeout=120).stdout
    streams = json.loads(run("ffprobe", "-count_frames", "-show_streams", "-of", "json", str(path)))["streams"]
    video = next(s for s in streams if s["codec_type"] == "video")
    audio = next(s for s in streams if s["codec_type"] == "audio")
    run("ffmpeg", "-nostdin", "-xerror", "-i", str(path), "-map", "0:v:0", "-map", "0:a:0", "-f", "null", "-")
    pcm = array.array("h")
    pcm.frombytes(run("ffmpeg", "-nostdin", "-xerror", "-i", str(path), "-map", "0:a:0",
                      "-ac", "1", "-ar", "24000", "-f", "s16le", "-"))
    require(pcm and max(map(abs, pcm)) > 0, f"Silent or empty decoded audio: {path}")
    return {"video_codec": video["codec_name"], "decoded_frames": int(video["nb_read_frames"]),
            "size": [video["width"], video["height"]], "duration_seconds": float(video["duration"]),
            "audio_codec": audio["codec_name"], "decoded_pcm_samples_at_24k": len(pcm),
            "pcm_rms": round(math.sqrt(sum(v*v for v in pcm) / len(pcm)), 2)}


class Project:
    def __init__(self, db, workspace, project):
        self.db = db
        self.id = project
        self.directory = inside(workspace / "projects", project)

    def asset(self, binding):
        row = self.db.execute("SELECT path,sha256 FROM assets WHERE project=? AND id=?",
                              (self.id, binding["id"])).fetchone()
        require(row, f"Unregistered project asset: {binding['id']}")
        path = inside(self.directory, row[0])
        require(digest(path) == row[1] == binding["sha256"], f"Asset hash mismatch: {path}")
        return path

    def job(self, job):
        row = self.db.execute("SELECT state,snapshot,plan FROM jobs WHERE project=? AND id=?",
                              (self.id, job)).fetchone()
        require(row, f"Unknown project job: {job}")
        return row[0], json.loads(row[1]), json.loads(row[2] or "null")

    def messages(self, kind, job):
        rows = self.db.execute("SELECT id,payload FROM messages WHERE project=? AND kind=? "
                               "AND json_extract(payload,'$.job')=? ORDER BY id", (self.id, kind, job))
        return [(i, json.loads(v)) for i, v in rows]

    def checkpoints(self, job):
        state, _, plan = self.job(job)
        require(plan and len(plan["shots"]) == 4, "No persisted four-shot plan")
        shots = {}
        for message_id, item in self.messages("shot_ready", job):
            key = str(item["index"])
            require(key not in shots, f"Duplicate completion message for shot {key}")
            video = self.asset(item["video"])
            receipt = self.asset(item["receipt"])
            receipt_data = load(receipt)
            folder = receipt.parent
            require(receipt_data["state"] == "completed" and receipt_data["video_backend"] == "h3",
                    f"Missing complete H3 output: {key}")
            prompt, _ = service_job(folder, "video", "h3", receipt_data["runtime"])
            files = [video, receipt, self.asset(item["first_frame"]), folder / "video-job.json",
                     folder / "video-workflow.json", folder / "video-history.json"]
            shots[key] = {"message_id": message_id, "asset_id": item["video"]["id"], "prompt_id": prompt,
                          "files": {p.relative_to(self.directory).as_posix():
                                    {"sha256": digest(p), "mtime_ns": p.stat().st_mtime_ns} for p in files}}
        return {"project": self.id, "job": job, "state": state, "captured_unix": time.time(), "shots": shots}

    def film(self, job, generated):
        state, snapshot, plan = self.job(job)
        require(state == "complete" and plan["script"] and plan["segments"] and len(plan["shots"]) == 4
                and plan["model"] == "videoengine-qwen3-4b", f"Missing four-shot Qwen plan: {job}")
        directory = inside(self.directory / "productions", job)
        require(load(directory / "plan.json") == plan, f"Plan file and project differ: {job}")
        videos = self.messages("video", job)
        require(len(videos) == 1, f"Expected one finished cut: {job}")
        film = videos[0][1]
        edit = load(self.asset(film["receipt"]))
        require(film["cuts"] == edit["shots"] and len(film["shots"]) == len(edit["shots"]) == 4,
                f"Edit and published cut disagree: {job}")
        ready = self.messages("shot_ready", job)
        require([s for _, s in ready] == film["shots"], f"Published shots and progress records differ: {job}")
        actual_jobs = {path.resolve() for path in directory.rglob("video-job.json")}
        used_jobs, shot_reports = set(), []
        for i, (item, cut) in enumerate(zip(film["shots"], edit["shots"]), 1):
            require(item["index"] == cut["shot"] == i, f"Unexpected shot order: {job}")
            path = self.asset(item["video"])
            require((directory / cut["source"]).resolve() == path and cut["source_sha256"] == item["video"]["sha256"],
                    f"Timeline source differs from project asset: {i}")
            record = self.asset(item["receipt"])
            r = load(record)
            folder = record.parent
            require(r["state"] == "completed" and r["video_backend"] == "h3" and r["video"]["model"] == "MiniMax H3"
                    and path == inside(folder, r["video"]["file"]) and digest(path) == r["video"]["sha256"]
                    and digest(inside(folder, r["video"]["native_file"])) == r["video"]["native_sha256"],
                    f"H3 output mismatch: shot {i}")
            prompt, graph = service_job(folder, "video", "h3", r["runtime"])
            if i in generated:
                used_jobs.add((folder / "video-job.json").resolve())
            binding = snapshot["selected_frames"][str(i)]
            selected = r["selected_frame"]
            require(binding["image"] == selected["image"], f"First frame differs from approval: shot {i}")
            original = self.asset(binding["image"])
            require(digest(inside(folder, r["reference"]["file"])) == binding["image"]["sha256"]
                    == r["reference"]["sha256"], f"Original frame to video mismatch: shot {i}")
            actual = self.asset(item["first_frame"])
            sha = digest(actual)
            require(sha == selected["actual_sha256"] == r["first_frame"]["sha256"],
                    f"Prepared frame hash mismatch: {i}")
            bound_image(graph, r["video_input"], sha)
            details={"shot": i, "source_sha256": digest(path), "asset_id": item["video"]["id"],
                     "video_prompt_id": prompt, "first_frame": first_frame(original)}
            if binding.get("cut_frame") and binding.get("planned"):
                details["planned_first_frame"]=first_frame(self.asset(binding["planned"]["image"]))
            shot_reports.append(details)
        require(used_jobs <= actual_jobs, f"Missing video job in {job}")
        previous_attempts = []
        for path in sorted(actual_jobs - used_jobs):
            attempt = load(path)
            parts = path.relative_to(directory).parts
            require(len(parts) >= 3 and parts[0] == "shots" and int(parts[1]) in generated
                    and attempt["state"] in {"rejected", "failed"},
                    f"Unexpected video inference in {job}: {path}")
            previous_attempts.append({"shot": int(parts[1]), "state": attempt["state"],
                                      "prompt_id": attempt["prompt_id"]})
        exports = {}
        for kind, key in (("video", "video"), ("cover", "cover"), ("title", "title_file")):
            path = self.asset(film[key])
            e = edit["exports"][kind]
            require(path == inside(directory, e["file"]) and digest(path) == e["sha256"],
                    f"Export differs from edit: {kind}")
            exports[kind] = e
        media = decode(directory / exports["video"]["file"])
        require(media["decoded_frames"] == edit["output_frames"] and
                abs(media["duration_seconds"] - edit["duration_seconds"]) < 0.1, "Final stream differs from edit")
        return {"job": job, "text_model": plan["model"], "shots": shot_reports,
                "previous_failed_attempts": previous_attempts, "exports": exports,
                "decoded_media": media}, edit, film


def verify(proj, args):
    if args.capture or args.compare:
        now = proj.checkpoints(args.first)
        if args.capture:
            require(0 < len(now["shots"]) < 4 and now["state"] != "complete", "Capture requires a partially completed job")
            return now
        before = load(args.compare)
        require(before["project"] == proj.id and before["job"] == args.first and before["state"] != "complete"
                and 0 < len(before["shots"]) < 4 and now["state"] == "complete" and len(now["shots"]) == 4,
                "Expected the same partially finished job to reach completion")
        for i, old in before["shots"].items():
            require(old == now["shots"][i], f"Completed shot was rewritten: {i}")
        return {"project": proj.id, "job": args.first, "preserved_shots": sorted(before["shots"]),
                "completed_after_reopen": sorted(now["shots"].keys() - before["shots"].keys()), "after": now}

    require(args.retake and args.exports, "Specify --retake and --exports")
    idea = proj.db.execute("SELECT text FROM messages WHERE project=? AND role='user' ORDER BY id LIMIT 1",
                           (proj.id,)).fetchone()
    require(idea and re.search(r"[\u3400-\u9fff]", idea[0]), "No initial Chinese idea")
    _, snapshot, _ = proj.job(args.retake)
    target = set(snapshot["pickup_indices"])
    require(snapshot["source_job"] == args.first and len(target) == 1 and target <= set(range(1, 5)),
            "The selected retake is not a single shot from the first cut")
    first, edits, _ = proj.film(args.first, set(range(1, 5)))
    revised, new_edits, film = proj.film(args.retake, target)
    opening_models = {frame["model"] for shot in first["shots"]
                      for frame in (shot["first_frame"],shot.get("planned_first_frame")) if frame}
    require("ming" in opening_models and bool(opening_models & {"h3-image", "h3-pose-reference"}),
            "Missing verified scene master or verified H3-derived opening")
    prompt_ids = [s["video_prompt_id"] for s in first["shots"]]
    for i, (old, new) in enumerate(zip(first["shots"], revised["shots"]), 1):
        if i in target:
            require(old["source_sha256"] != new["source_sha256"], "Retake source unchanged")
            prompt_ids.append(new["video_prompt_id"])
        else:
            require(old == new, f"Untargeted source changed: {i}")
            keep = lambda cut: {k: v for k, v in cut.items() if k != "source"}
            require(keep(edits["shots"][i-1]) == keep(new_edits["shots"][i-1]), f"Reused edit changed: {i}")
    require(len(set(prompt_ids)) == 5, "Expected five distinct H3 prompt IDs")
    exports = proj.messages("export", args.retake)
    require(exports, "The workbench did not issue an export for this retake")
    for kind, key in (("video", "video"), ("cover", "cover"), ("title", "title_file")):
        exported = revised["exports"][kind]
        saved = inside(args.exports, exported["file"])
        require(saved != proj.asset(film[key]) and digest(saved) == exported["sha256"]
                and exports[-1][1][key] == film[key], f"Download mismatch: {kind}")
    return {"project": proj.id, "chinese_idea": idea[0], "first": first, "retake": revised,
            "retaken_shot": target.pop(), "downloaded_export_message": exports[-1][0]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", required=True, type=Path)
    parser.add_argument("--project", required=True)
    parser.add_argument("--first", required=True)
    parser.add_argument("--retake")
    parser.add_argument("--exports", type=Path)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--capture", action="store_true")
    group.add_argument("--compare", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        db_path = args.workspace.resolve() / "workspace.sqlite3"
        with sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True) as db:
            db.execute("BEGIN")
            details = verify(Project(db, args.workspace.resolve(), args.project), args)
        report = {"verified": True, **details}
    except (ValueError, OSError, sqlite3.Error, KeyError, TypeError, StopIteration, IndexError,
            subprocess.SubprocessError) as exc:
        report = {"verified": False, "project": args.project, "job": args.first, "error": repr(exc)}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{'Verified' if report['verified'] else report['error']}: {args.output}")
    return 0 if report["verified"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
