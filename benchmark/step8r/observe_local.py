"""Local observer for the already installed 8 GB candidate. No installation or generation."""
import argparse
import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import uuid

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from benchmark.step8r import a6_collect
from tools import step6_offline

MANIFEST = "dfa94894b08fa281d980f5e97dc2c6fd1c4caaba2adbe0f1672ed667b998c7f4"
APP = "cf0d3e41468f991662ad3446657f580d641fede22ecca29d02f53e9bcadecb07"
LAUNCHER = "663bc2680c75424424ecc78f4a9eb54a88960085b3b8ba784bf0f9fac2933ce3"
OPEN = "eaf669d55fb7d8faf67f73140e87fe6f3c33fa24028bc937f556209fe2a9eeed"
KEY = MANIFEST[:24]
INSTALL = ROOT / ".videoengine/step8r-clean-install" / KEY
MEDIA = ROOT / ".videoengine/step8r-media" / KEY
SLOT = INSTALL / "versions" / KEY
HOME = INSTALL / "workspace"
PY = SLOT / "cache/h3-first-frame/runtime/venv/Scripts/python.exe"
EXE = INSTALL / "VIDEOENGINE.exe"
read, sha, require = a6_collect.read, a6_collect.sha, a6_collect.require


def utc():
    return datetime.now(timezone.utc).isoformat()


def verify_candidate():
    active = read(INSTALL / "active.json")
    receipt = read(SLOT / "install-receipt.json")
    proof = read(SLOT / "selfcheck/verified.json")
    work = read(INSTALL / "recovery/active.json")
    require((INSTALL / active["slot"]).resolve() == SLOT.resolve() == Path(receipt["root"]).resolve()
            and receipt["manifest"] == MANIFEST and active.get("manifest", MANIFEST) == MANIFEST
            and active["version"] == receipt["version"] == "1.6-step8r", "激活版本或安装槽不匹配。")
    require(Path(work["home"]).resolve() == HOME.resolve()
            and work["id"] == read(HOME / "workspace-id.json")["id"], "工作区已切换，保留原数据并停止。")
    require(sha(EXE) == LAUNCHER and sha(INSTALL / "installer/open.ps1") == OPEN and PY.is_file(),
            "启动器或运行环境与候选不符。")
    require(proof["state"] == "passed" and sha(SLOT / "selfcheck/shot.mp4") == proof["video_sha256"]
            == "24752f1ec10170d64ba5395d8ddfa0ec8fa1d5beacaceed8b1ce9dd9a71a6eff"
            and Path(receipt["selfcheck"]).resolve() == (SLOT / "selfcheck/verified.json").resolve(),
            "原自检记录与短片不匹配。")
    cfg = {"release_dir": str(MEDIA), "app": str(SLOT / "app"), "app_sha256": APP,
           "manifest": MANIFEST, "version": active["version"]}
    a6_collect.verify_release(cfg)
    plan = receipt["initial_plan"]
    hardware = plan["Hardware"]
    gpu = hardware["Gpu"]
    require(gpu["Uuid"] == active["gpu_uuid"] and plan["ManifestHash"] == MANIFEST,
            "激活的显卡或预检清单与安装回执不一致。")
    return {**{k:cfg[k] for k in ("manifest", "version", "app_sha256")}, "workspace_id": work["id"],
            "installed_gpu": gpu["Name"], "driver_at_install": gpu["Driver"],
            "memory_bytes_at_install": hardware["Memory"]["TotalBytes"],
            "required_free_bytes_at_install": plan["RequiredFreeBytes"],
            "downloaded_bytes_at_install": receipt["http_response_bytes"],
            "selfcheck_frames": proof["stream"]["decoded_frames"],
            "selfcheck_sha256": proof["video_sha256"], "installation_seconds": receipt["seconds"],
            "A1": "仅核验既有工程安装及自检片，不能证明新用户亲自首装。"}


def process_info(pid):
    """Read the process image and exact Windows start time used by the installed launcher."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    h = kernel.OpenProcess(0x1000, False, pid)
    if not h:
        raise ctypes.WinError(ctypes.get_last_error())
    handle = wintypes.HANDLE(h)
    try:
        buf = ctypes.create_unicode_buffer(32768)
        length = wintypes.DWORD(len(buf))
        if not kernel.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(length)):
            raise ctypes.WinError(ctypes.get_last_error())
        stamps = [ctypes.c_ulonglong() for _ in range(4)]
        if not kernel.GetProcessTimes(handle, *(ctypes.byref(s) for s in stamps)):
            raise ctypes.WinError(ctypes.get_last_error())
        return Path(buf.value).resolve(), stamps[0].value + 504911232000000000
    finally:
        kernel.CloseHandle(handle)


def service():
    state = read(INSTALL / "server.json")
    pid, port = int(state["process"]), int(state["port"])
    require(0 < port < 65536 and 0 < pid < 2**32, "服务信息异常。")
    image, ticks = process_info(pid)
    require(image == PY.resolve() and str(ticks) == str(state["started"]), "运行进程与候选不匹配。")
    netstat = Path(os.environ["SystemRoot"]) / "System32/netstat.exe"
    lines = subprocess.check_output([str(netstat), "-ano", "-p", "TCP"], timeout=10,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    require(any(len(parts) >= 4 and parts[0] == b"TCP" and parts[1] == f"127.0.0.1:{port}".encode()
                and parts[2] == b"0.0.0.0:0" and parts[-1] == str(pid).encode() for line in lines.splitlines()
                if (parts := line.split())), "工作台监听端口或进程不匹配。")
    return {"pid":pid, "port":port, "started":str(ticks)}


def sample():
    # Avoid even the existing connection tests while the host has a public route.
    try:
        if step6_offline.public_routes(step6_offline.active_interfaces()):
            return {"at":utc(), "pass":False, "reason":"检测到可用公网路由"}
        data = step6_offline.sample("host-disconnected")
        return {"at":utc(), **{k:data[k] for k in ("pass","loopback_connect_code",
                "external_tcp_443_codes","public_route_count")}}
    except Exception as exc:
        return {"at":utc(), "pass":False, "reason":type(exc).__name__}


def network_review(rows, start, finish):
    times = [datetime.fromisoformat(r["at"]) for r in rows]
    gaps = [(b-a).total_seconds() for a,b in zip(times, times[1:])]
    valid = (len(rows) >= 2 and times[0] <= datetime.fromisoformat(start)
             < datetime.fromisoformat(finish) <= times[-1]
             and all(0 < gap <= 12 for gap in gaps) and all(r.get("pass") is True for r in rows))
    return {"mode":"host-disconnected", "covered":valid, "count":len(rows),
            "failed":sum(r.get("pass") is not True for r in rows), "max_gap_s":max(gaps,default=None)}


def save(path, data):
    with path.open("x",encoding="utf-8") as out:
        json.dump(data, out, ensure_ascii=False, indent=2)


def movie_info(movie):
    probe = SLOT / "cache/bin/ffprobe.exe"
    require(sha(probe) == "a6618e99bb58869ded3c6f37b53aa1a8d701c3591dbb7b5b317d47369c112be2",
            "本地媒体探测工具与锁定版本不一致。")
    data = subprocess.check_output([
        str(probe), "-v", "error", "-protocol_whitelist", "file", "-show_entries",
        "stream=codec_type,codec_name,width,height,field_order,avg_frame_rate,nb_frames,duration",
        "-of", "json", str(movie)], timeout=25, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    streams = json.loads(data)["streams"]
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    require(video and video.get("height") and video.get("width"), "无法确认实际画幅。")
    return {"streams":streams, "short_edge_px": min(video["height"],video["width"]),
            "has_audio":any(s.get("codec_type") == "audio" for s in streams)}


def feedback():
    result = {}
    for key, question in (("new_subject","本次是否由你提出不同于咖啡馆题的新创意"),
                          ("independent","是否亲自完成首剪、单镜修改、选版与下载"),
                          ("watched","是否正常速度观看和比较了两个版本"),
                          ("adopt","是否愿意采用下载的版本")):
        answer = input(question + "？[y 是 / n 否 / 回车未确认] ").strip().lower()
        result[key] = {"y":"yes","n":"no","是":"yes","否":"no"}.get(answer,"unreported")
    result["reference"] = input("对看参考片段及时间点（没有则留空） ").strip()
    result["notes"] = input("在哪一步需要帮助？画面、声音及采用意见（可留空） ").strip()
    return result


def run(identity):
    from benchmark.step8r import a6_review
    print("仅用于你下一次确实要做的新片。本机已装的 dfa94894，不会自动拍摄或重新安装。")
    print("请先自行断开外网并保留本机回环。全程无需联网，保留这个窗口，下载完成后再回到这里。")
    print("约每 5 秒检查本机回环、公网路由及对公网 IP 的 TCP 连通性，不发送作品，只保存本机记录。")
    if input("准备好请按回车，输入 Q 退出。").strip():
        return
    initial = sample()
    require(initial["pass"], "断网或回环条件未满足。没有启动工作台，请检查网络状态。")
    prior = a6_review.baseline(HOME)
    folder = ROOT / ".videoengine/step8r-observations" / (datetime.now().strftime("%Y%m%d-%H%M%S-")+uuid.uuid4().hex[:8])
    folder.mkdir(parents=True)
    print("本次记录目录", folder)
    rows = []
    stop = threading.Event()
    def log(row):
        with (folder/"network.jsonl").open("a", encoding="utf8") as out:
            out.write(json.dumps(row,ensure_ascii=False)+"\n")
        rows.append(row)
    def monitor():
        warned = False
        while not stop.wait(5):
            row = sample()
            log(row)
            if not row["pass"] and not warned:
                warned = True
                print("\n断网记录出现缺口，A2 将单列。请继续保存作品，A6 可独立核对。")
    log(initial)
    started = utc()
    save(folder/"start.json",{"candidate":identity,"at":started,"existing_projects":prior})
    finished = None
    result = None
    watcher = threading.Thread(target=monitor,daemon=True)
    watcher.start()
    try:
        launched = subprocess.run([str(EXE)],cwd=INSTALL,timeout=180,check=False)
        require(launched.returncode == 0, "工作台入口未能打开，请保留现有安装。")
        server = service()
        print("已核对候选服务。请点「新建项目」，用中文提出自己的新题材，建议先做两镜。")
        print("看首剪，要求「只改第 N 镜」，比较两版，再发「导出第 N 版」。把导出卡的 MP4 下载到工作区外。")
        while True:
            raw = input("把实际下载的 MP4 拖入这里并回车，输入 Q 结束。").strip().strip('"')
            if raw.lower() == "q":
                return
            try:
                movie = Path(raw).resolve(strict=True)
                require(movie.is_file() and movie.suffix.lower()==".mp4" and not movie.is_relative_to(HOME.resolve()),
                        "请选刚下载的 MP4，不能选工作区内的原始文件。")
                result = a6_review.review(HOME, prior, movie, started)
                break
            except (ValueError, OSError, KeyError) as exc:
                print("未匹配本次下载。",exc)
    finally:
        finished = utc()
        stop.set()
        watcher.join(10)
        require(not watcher.is_alive(),"网络采样未正常结束。已留下原始记录。")
        log(sample())
        net = network_review(rows,started,finished)
        save(folder/"network.json", {"started":started,"finished":finished,"network":net,
             "download_matched":result is not None})
        print("已结束采样，可以恢复网络。")
    same = False
    try:
        same = service() == server and verify_candidate() == identity
    except (ValueError, OSError, KeyError, subprocess.SubprocessError):
        pass
    try:
        result["media"] = movie_info(movie)
    except (ValueError, OSError, KeyError, subprocess.SubprocessError) as exc:
        result["media"] = {"unverified":type(exc).__name__}
        print("无法读取成片元数据，已保留工单和下载核对结果。")
    save(folder/"checks.json", {"candidate":identity,"server":server,"same_service_at_end":same,
         "started":started,"finished":finished,"network":net,"project_review":result,
         "status":"待核对。采样、工单和本人反馈分开判定。"})
    print("网络采样覆盖完整" if net["covered"] else "网络证据不完整，已保留独立创作记录。")
    if not same:
        print("服务身份有变化，需核对该次版本。")
    save(folder/"feedback.json",{"at":utc(),"operator":feedback()})
    print("已保存本机记录，未上传影片或自动签收。",folder)


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--record",action="store_true")
    args=p.parse_args()
    identity=verify_candidate()
    print("安装及自检片匹配",identity["version"],KEY)
    if args.record:
        run(identity)


if __name__=="__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print("\n已停止记录。原项目保留。")
        sys.exit(2)
    except Exception as exc:
        print("未完成，已保留原安装和项目。",exc)
        sys.exit(1)
