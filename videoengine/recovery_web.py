"""Local recovery screen, including startup when the original database is unavailable."""

import asyncio
from datetime import datetime
from html import escape
from pathlib import Path
import sqlite3

from aiohttp import web

from .recovery import MigrationRequired, NewerFormat, RecoveryError
from .workspace_format_web import attach_format_page


def attach(app, store, home, wid, *, problem="", workspace=None, restart=None):
    if isinstance(problem, (MigrationRequired, NewerFormat)):
        return attach_format_page(app, store, home, problem, restart)

    def options(broken):
        ids = [wid] if broken and wid else store.known_ids()
        return sorted(
            ((i, p) for i in ids for p in store.points(i)),
            key=lambda pair: pair[1],
            reverse=True,
        )

    async def page(request):
        issue = str(problem)
        if not issue and workspace:
            try:
                store.preflight(home, wid)
            except (RecoveryError, OSError, sqlite3.Error) as exc:
                issue = str(exc)
        points = options(bool(issue))
        rows = []
        for identity, point in points:
            try:
                _, entry = store.manifest(identity, point)
                local = (
                    datetime.fromisoformat(entry["time"])
                    .astimezone()
                    .strftime("%Y-%m-%d %H:%M:%S %z")
                )
                text = f"{local} · {entry['reason']} · {entry['counts']['projects']} 个项目"
                if identity != wid:
                    text += f" · 工作区 {identity[:8]}"
            except (RecoveryError, ValueError, KeyError):
                rows.append(f"<option disabled>{escape(point)} · 清单无法读取</option>")
                continue
            if entry.get("version"):
                text += f" · 制作 {entry['version'][:10]}"
            rows.append(f'<option value="{escape(point)}">{escape(text)}</option>')

        def form(action, content, label):
            return (
                f'<form data-action="{action}">{content}<button>{label}</button></form>'
            )

        target = '<label>新的目录（完整路径）<input name="path" required></label>'
        body = f"<h1>工作区恢复</h1><p>当前工作区 <code>{escape(str(home))}</code></p>"
        if issue:
            body += f'<p role="alert">原工作区不可用。{escape(issue)}</p>'
        else:
            body += '<p><a href="/">返回创作工作台</a></p>'
            body += form("backup", "", "立即创建恢复点")
        if store.last_error:
            body += f'<p role="alert">上次备份失败：{escape(store.last_error)}</p>'
        body += f"<p>恢复点包含本工作区所有本地用户的项目和素材。备份位置 <code>{escape(str(store.root))}</code></p>"
        if points:
            body += form(
                "restore",
                '<label>恢复点（本地时间，最新在前）<select name="point">'
                + "".join(rows)
                + "</select></label>"
                + target,
                "恢复到新目录并打开" if issue else "还原一份独立副本",
            )
        else:
            body += "<p>当前工作区还没有完整恢复点。</p>"
        if issue:
            body += form(
                "locate",
                '<label>原工作区现在所在的目录<input name="path" required></label>',
                "核对身份并打开",
            )
            body += form("new", target, "明确新建独立工作区")
        html = (
            """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
        <title>工作区恢复 · VIDEOENGINE</title><style>body{font:16px/1.6 system-ui,sans-serif;max-width:760px;margin:6vh auto;padding:0 20px;color:#202421}
        form{border-top:1px solid #ced6cc;padding:16px 0}input,select{display:block;max-width:100%;width:100%;box-sizing:border-box;padding:6px}button{margin-top:10px;padding:8px 12px}code{overflow-wrap:anywhere}[role=alert]{color:#863827}</style><main>"""
            + body
            + """<output aria-live="polite"></output></main><script>
        const out=document.querySelector('output');
        document.querySelectorAll('form').forEach(f=>f.onsubmit=async e=>{
          e.preventDefault();const b=f.querySelector('button');b.disabled=true;out.textContent='正在处理…';
          try{const r=await fetch('/api/recovery/'+f.dataset.action,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(Object.fromEntries(new FormData(f)))});
          if(!r.ok)throw Error(await r.text());const v=await r.json();out.textContent=v.message;
          if(v.reopen){const t=setInterval(async()=>{try{if((await fetch('/api/profiles')).ok){clearInterval(t);location.href='/';}}catch{}},700);}
          else if(f.dataset.action==='backup')location.reload();}catch(e){out.textContent=e.message;}finally{b.disabled=false;}});
        </script></html>"""
        )
        return web.Response(
            text=html, content_type="text/html", headers={"Cache-Control": "no-store"}
        )

    operation_lock = asyncio.Lock()

    async def act(request):
        if request.content_type != "application/json":
            raise web.HTTPUnsupportedMediaType()
        data = await request.json()
        action = request.match_info["action"]
        try:
            async with operation_lock:
                broken = bool(problem)
                if not broken:
                    try:
                        store.preflight(home, wid)
                    except (RecoveryError, OSError, sqlite3.Error):
                        broken = True
                if broken and workspace and workspace.tasks:
                    raise RecoveryError(
                        "工作台还在处理任务。请在任务停止后切换工作区。"
                    )
                if action == "backup" and not broken and workspace:
                    async with workspace.gpu:
                        point = await asyncio.to_thread(
                            workspace.checkpoint, "手动保存"
                        )
                    if not point:
                        raise RecoveryError(store.last_error or "备份失败。")
                    return web.json_response(
                        {"message": "恢复点已保存。", "point": point["point"]}
                    )
                location = str(data.get("path", "")).strip()
                if not location or not Path(location).is_absolute():
                    raise RecoveryError("请输入完整的本地目录路径。")
                dest = Path(location).resolve()
                if dest.is_relative_to(store.root) or store.root.is_relative_to(dest):
                    raise RecoveryError("恢复目录和工作区必须分开。")
                if action == "restore":
                    if dest.is_relative_to(home) or home.is_relative_to(dest):
                        raise RecoveryError("恢复副本必须位于原工作区之外。")
                    point = str(data.get("point", ""))
                    selected = next((i for i, p in options(broken) if p == point), None)
                    if not selected:
                        raise RecoveryError("找不到所选恢复点。")
                    await asyncio.to_thread(store.restore, selected, point, dest)
                    if not broken:
                        return web.json_response(
                            {"message": f"已校验并还原副本至 {dest}", "path": str(dest)}
                        )
                elif broken and action == "locate":
                    selected, kind = await asyncio.to_thread(
                        store.preflight, dest, wid, verify_assets=True
                    )
                    if kind != "existing":
                        raise RecoveryError("此目录没有已登记的工作区身份。")
                elif broken and action == "new":
                    if dest.exists():
                        raise RecoveryError("请选择尚不存在的新目录，以保留原现场。")
                    if dest.is_relative_to(home) or home.is_relative_to(dest):
                        raise RecoveryError("新工作区应位于原工作区之外。")
                    from .app import Workspace

                    # Initialize before switching the registered home. Keep the old points.
                    dest.mkdir(parents=True, exist_ok=False)
                    fresh = Workspace(dest, recovery=store, new_workspace=True)
                    selected = fresh.wid
                else:
                    raise RecoveryError("当前状态不支持此操作。")
                store.select(dest, selected)
                if restart:
                    restart()
                return web.json_response(
                    {"message": f"工作区已就绪：{dest}", "reopen": True}
                )
        except (ValueError, OSError, sqlite3.Error, RecoveryError) as exc:
            raise web.HTTPConflict(text=str(exc)) from exc

    app.router.add_get("/recovery", page)
    if problem:
        app.router.add_get("/", page)
    app.router.add_post("/api/recovery/{action}", act)
    return page
