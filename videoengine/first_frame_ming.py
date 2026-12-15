"""Generate a project opening image from its Chinese shot description with local Ming 0.2."""

import hashlib
import json
import math
import os
from pathlib import Path
import secrets
import shutil
import time
from urllib.parse import urlencode

from PIL import Image

from . import compat07, h3, media
from .paths import CACHE_ROOT
from .recovery import write_json


CACHE = CACHE_ROOT / "ming-image-0.2"
SERVICE = Path(os.environ.get("VIDEOENGINE_MING_SERVICE", CACHE / "service"))
PORT = int(os.environ.get("VIDEOENGINE_MING_PORT", 8213))
SPEC = Path(__file__).resolve().parents[1] / "benchmark/first-frame-models/ming/models.json"
MODEL = "inclusionAI/Ming-Image-0.2-Design"
COMFY_REVISION = "026ed501e0acf92f3066cfe5075ca3b85629e31e"
COMFY_ROOT = CACHE / "runtime" / ("ComfyUI-" + COMFY_REVISION)


def _specs():
    return json.loads(SPEC.read_text(encoding="utf-8"))


def installed():
    try:
        return (
            (CACHE / "packages/comfy_kitchen-0.2.42.dist-info/METADATA").is_file()
            and (COMFY_ROOT / "main.py").is_file()
            and compat07.torch_marker(h3.DEPLOYMENT).is_file()
            and all((CACHE / "models" / s["folder"] / s["name"]).stat().st_size == s["size"]
                    for s in _specs())
        )
    except OSError:
        return False


def graph(prompt, width, height, seed):
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("请给出生成首帧的中文分镜。")
    if min(width, height) < 64 or width % 16 or height % 16:
        raise ValueError("首帧的宽和高须为 16 的倍数且至少为 64。")
    names = {s["folder"]: s["name"] for s in _specs()}

    def node(kind, **inputs):
        return {"class_type": kind, "inputs": inputs}

    return {
        "1": node("UNETLoader", unet_name=names["diffusion_models"], weight_dtype="default"),
        "23": node("CLIPLoader", clip_name=names["text_encoders"], type="qwen_image", device=compat07.clip_device()),
        "14": node("VAELoader", vae_name=names["vae"]),
        "40": node("CLIPTextEncode", clip=["23", 0], text=prompt),
        "68": node("ModelAttentionBackend", model=["1", 0], attention=compat07.attention()),
        "42": node("ModelSamplingFlux", model=["68", 0], max_shift=1.15, base_shift=0.5, width=width, height=height),
        "73": node("BasicGuider", model=["42", 0], conditioning=["40", 0]),
        "21": node("BasicScheduler", model=["42", 0], scheduler="simple", steps=12, denoise=1.0),
        "18": node("KSamplerSelect", sampler_name="euler"),
        "26": node("RandomNoise", noise_seed=seed),
        "41": node("EmptyLatentImage", width=width, height=height, batch_size=1),
        "3": node("SamplerCustomAdvanced", noise=["26", 0], guider=["73", 0], sampler=["18", 0],
                  sigmas=["21", 0], latent_image=["41", 0]),
        "15": node("VAEDecode", samples=["3", 0], vae=["14", 0]),
        "58": node("SaveImage", images=["15", 0], filename_prefix="first-frames/ming"),
    }


def start_service():
    if not installed():
        raise RuntimeError("Ming-Image-0.2-Design 的本机运行库或三份权重尚未准备好。")
    specs = _specs()
    for s in specs:
        path = CACHE / "models" / s["folder"] / s["name"]
        stat = path.stat()
        if h3._digest(path, stat.st_size, stat.st_mtime_ns) != s["sha256"]:
            raise ValueError(f"Ming 权重文件校验失败：{s['name']}")
    api, system = h3.connect_runtime(PORT, SERVICE, CACHE / "models", {}, (),
                                     extra_packages=(CACHE / "packages",), vae_precision="bf16", comfy_root=COMFY_ROOT)
    return api, {"comfyui": system["comfyui_version"], "pytorch": system["pytorch_version"],
                 "comfy_commit": COMFY_REVISION, "comfy_kitchen": "0.2.42", "argv": system["argv"], "models": specs}


def generate(prompt, output_dir, progress=lambda message: None, *, width=768, height=1024, seed=None):
    """Return the original PNG. The adjacent receipt binds it to one local ComfyUI job."""
    dest = Path(output_dir)
    dest.mkdir(parents=True, exist_ok=True)
    image, receipt = dest / "first-frame.png", dest / "receipt.json"
    record = json.loads(receipt.read_text(encoding="utf-8")) if receipt.exists() else {}
    if seed is None:
        seed = record.get("seed")
    if seed is None:
        seed = secrets.randbits(63)
    flow = graph(prompt, width, height, seed)
    if record and (record["prompt"], record["width"], record["height"], record["seed"]) != (prompt, width, height, seed):
        raise ValueError("这个候选已绑定原分镜与生成规格，请为修改后的要求新建候选。")
    if record.get("state") == "completed" and image.is_file():
        if hashlib.sha256(image.read_bytes()).hexdigest() == record["sha256"]:
            return image
    if not record:
        record = {"state": "preparing", "model": MODEL, "quantization": "Yebisu W4A8 mix (DiT and text encoder), BF16 VAE",
                  "seed": seed, "width": width, "height": height, "prompt": prompt, "reference_images": [],
                  "started_at": time.time(), "workflow": "first-frame-workflow.json", "job": "first-frame-job.json"}
        write_json(receipt, record)
    api = None
    try:
        progress("正在检查 Ming 0.2 本地环境。")
        api, runtime = start_service()
        record.update(state="running", runtime=runtime)
        record.pop("error", None)
        write_json(receipt, record)
        progress("正在用中文分镜生成首帧。")
        output = media._job(api, flow, dest, "first-frame", 2400, progress)
        temp = dest / "first-frame.partial.png"
        with api.open("/view?" + urlencode(output), timeout=90) as response, temp.open("wb") as writer:
            shutil.copyfileobj(response, writer)
        with Image.open(temp) as im:
            if im.format != "PNG" or im.size != (width, height):
                raise ValueError("Ming 返回的图片规格与本次工单不同。")
            im.load()
        os.replace(temp, image)
        job = json.loads((dest / "first-frame-job.json").read_text(encoding="utf-8"))
        record.update(state="completed", prompt_id=job["prompt_id"], image=image.name,
                      sha256=hashlib.sha256(image.read_bytes()).hexdigest(),
                      elapsed_seconds=round(time.time() - record["started_at"], 3))
        write_json(receipt, record)
        return image
    except Exception as exc:
        record.update(state="error", error=str(exc))
        write_json(receipt, record)
        raise
    finally:
        media._release_models(api)


def _paired_matte_rows(rgb):
    """Find two flat near-black bands with matching thickness and hard, image-wide cuts."""
    import numpy as np

    levels = rgb.max(axis=2)
    n = levels.shape[0]
    limit = int(.22*n)
    if limit < 4:
        return None

    def thickness(edge):
        sample = edge[:limit+5]
        flat = ((np.percentile(sample,95,axis=1)<=8) & (np.median(sample,axis=1)<=4)
                & (sample.std(axis=1)<=3.4))
        ends = np.flatnonzero(~flat)
        if not len(ends):
            return None
        rows = int(ends[0])
        if not max(4,round(.009*n)) <= rows <= limit:
            return None
        # A dark tunnel, vignette or gradual exposure ramp can be dark across
        # the frame without having a single sharp edge at the same row.
        changes=[]
        for block in np.array_split(sample,8,axis=1):
            outer=float(np.median(block[rows-3:rows]))
            inner=float(np.median(block[rows+1:rows+4]))
            changes.append(inner - outer)
        return rows if sum(c>=15 for c in changes)>=6 and np.median(changes)>=22 else None

    first,last = thickness(levels),thickness(levels[::-1])
    if first is None or last is None or abs(first-last)>max(2,round(.06*min(first,last))):
        return None
    return first,last


def _fit_scene_reference(file, receipt, width, height):
    """Derive a full-frame master from a verified automatic Ming render with paired mattes."""
    import numpy as np

    with Image.open(file) as im:
        source=im.convert("RGB")
    pixels=np.asarray(source)
    vertical=_paired_matte_rows(pixels)
    horizontal=_paired_matte_rows(pixels.transpose(1,0,2))
    if not vertical and not horizontal:
        return file,None
    top,bottom=vertical or (0,0)
    left,right=horizontal or (0,0)
    x0,y0,x1,y1=left,top,source.width-right,source.height-bottom
    gcd=math.gcd(width,height)
    rw,rh=width//gcd,height//gcd
    k=min((x1-x0)//rw,(y1-y0)//rh)
    if k<1:
        return file,None
    crop_w,crop_h=k*rw,k*rh
    x=x0+(x1-x0-crop_w)//2
    y=y0+(y1-y0-crop_h)//2
    crop=(x,y,x+crop_w,y+crop_h)
    frame=source.crop(crop).resize((width,height),Image.Resampling.LANCZOS)
    folder=file.parent/"scene-crop"
    folder.mkdir(exist_ok=True)
    new=folder/"opening.png"
    temp=folder/"opening.writing.png"
    frame.save(temp,format="PNG")
    temp.replace(new)
    derivation={"method":"remove_paired_mattes_and_fit","source_file":file.name,"source_sha256":receipt["sha256"],
                "source_receipt_sha256":media._sha(file.parent/"receipt.json"),
                "source_size":list(source.size),"active_xyxy":[x0,y0,x1,y1],"crop_xyxy":list(crop),
                "output_size":[width,height],"resample":"LANCZOS"}
    record={"model":MODEL,"state":"completed","prompt":receipt["prompt"],"seed":receipt["seed"],
            "prompt_id":receipt["prompt_id"],"image":new.name,"sha256":media._sha(new),
            "width":width,"height":height,"derivation":derivation}
    write_json(folder/"receipt.json",record)
    return new, derivation


def scene_reference(prompt, output_dir, progress, *, width, height, expected_side=None, prop="", reflection=None):
    """Keep rejected genuine renders and make a new seed only for a proven defect."""
    from .opening_review import assess

    root = Path(output_dir)
    ledger = root / "reference-checks.json"
    checks = json.loads(ledger.read_bytes()) if ledger.exists() else []
    for item in checks:
        if item["accepted"]:
            path = (root/item["file"]).resolve()
            path.relative_to(root.resolve())
            if media._sha(path) != item["sha256"]:
                raise ValueError("已采用的主参考图发生变化。")
            if origin := item.get("derivation"):
                original = (path.parent.parent/origin["source_file"]).resolve()
                original.relative_to(root.resolve())
                if (media._sha(original) != origin["source_sha256"] or
                        media._sha(original.parent/"receipt.json") != origin["source_receipt_sha256"]):
                    raise ValueError("自动场景裁图的原始 Ming 文件或回执发生变化。")
            return path
    # Reopening a failed production can make another measured attempt. A single
    # invocation is bounded to its original request plus one fresh sample.
    for _ in range(2):
        attempt = len(checks) + 1
        dest = root if attempt == 1 else root / f"reference-attempt-{attempt:02}"
        extra = ""
        if checks:
            if checks[-1]["review"]["reason"] == "duplicated_panels":
                extra = "保持真实相机的透视，近处的地面和远处的环境沿画面纵深自然衔接。"
            elif checks[-1]["review"]["reason"] == "requested_reflection_unresolved":
                extra = "相机贴近窗边斜拍。真人的侧脸与玻璃内较淡的相对面孔同时清楚可见，窗框和窗外纹理勾勒出反射表面。"
            else:
                side = "右" if expected_side=="right" else "左"
                extra = f"从相机的方向看，唯一的把手清楚地伸向画面{side}侧。"
            progress(f"上一张主参考图未通过构图核对，正在另拍第 {attempt} 张。")
        seed = None if not checks else (int(checks[-1]["seed"]) + 0x1E3779B97F4A7C15) % 2**63
        file = generate(prompt+extra, dest, progress, width=width, height=height, seed=seed)
        # Use the real file, job and seed saved by generate (including on resume).
        receipt = json.loads((dest/"receipt.json").read_bytes())
        observed = media._sha(file)
        if observed != receipt["sha256"]:
            raise ValueError("主参考图与真实生成工单哈希不一致。")
        file,derived = _fit_scene_reference(file,receipt,width,height)
        review = assess(file, expected_side, prop)
        if reflection and not review["rejected"]:
            from .reflection import review as review_glass
            check=review_glass(file,reflection)
            review["reflection"]=check
            if check["state"]=="unresolved":
                review.update(rejected=True,reason="requested_reflection_unresolved")
        checks.append({"attempt":attempt,"file":str(Path(file).relative_to(root)),
                       "sha256":media._sha(file),"prompt_id":receipt["prompt_id"],"seed":receipt["seed"],
                       "accepted":not review["rejected"],"review":review})
        if derived:
            checks[-1]["derivation"] = derived
        write_json(ledger,checks)
        if not review["rejected"]:
            return file
    raise RuntimeError("主参考图连续未通过构图核对，候选和工单均已保存。可以在本项目继续制作。")
