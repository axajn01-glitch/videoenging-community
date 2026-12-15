"""Version-specific workspace startup screens. Neither screen starts production."""
import asyncio
from contextlib import closing
from html import escape
from pathlib import Path
import sqlite3

from aiohttp import web

from .recovery import MigrationRequired, RecoveryError, connect, inside


def screen(title, body):
    html = f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width"><title>{title} · VIDEOENGINE</title>
    <style>body{{font:16px/1.6 system-ui,sans-serif;max-width:760px;margin:5vh auto;padding:0 20px}}
    button{{font:inherit;padding:6px 12px}}code{{overflow-wrap:anywhere}}</style>
    <main><h1>{title}</h1>{body}</main></html>"""
    return web.Response(text=html, content_type="text/html", headers={"Cache-Control": "no-store"})


def attach_format_page(app, store, home, problem, restart):
    if isinstance(problem, MigrationRequired):
        lock = asyncio.Lock()

        async def page(request):
            titles = "".join(f"<li>{escape(t)}</li>" for t in problem.titles)
            body = f"""<p>将迁移 <code>{escape(str(home))}</code> 中的 {len(problem.titles)} 个项目。</p>
            <ul>{titles}</ul><p>确认后，工作台先保存数据库、素材和工单的恢复点，再转换格式。
            关闭此页可保留原格式。</p>
            <button data-workspace="{problem.wid}">备份并迁移</button><p role="status"></p>"""
            return screen("确认工作区迁移", body + MIGRATE_SCRIPT)

        async def migrate(request):
            if request.content_type != "application/json":
                raise web.HTTPUnsupportedMediaType()
            data = await request.json()
            if not isinstance(data, dict) or data.get("workspace") != problem.wid:
                raise web.HTTPConflict(text="待迁移的工作区已变更，请重新打开。")
            try:
                async with lock:
                    point = await asyncio.to_thread(store.migrate, home, problem.wid)
                    if restart:
                        restart()
            except (ValueError, OSError, sqlite3.Error, RecoveryError) as exc:
                raise web.HTTPConflict(text=str(exc)) from exc
            return web.json_response({"message": "迁移完成，正在重新打开工作台。",
                                      "reopen": bool(restart), "point": point["point"]})

        app.router.add_post("/api/recovery/migrate", migrate)
    else:
        async def page(request):
            body = [f"<p>{escape(str(problem))} 继续编辑时请打开兼容版本。</p>"]
            try:
                with closing(connect(home, "ro")) as db:
                    rows = db.execute(
                        """SELECT p.title, a.id FROM projects p
                           LEFT JOIN messages m ON m.project=p.id AND m.kind='video'
                           LEFT JOIN assets a ON a.project=p.id AND a.id=json_extract(m.payload,'$.video.id')
                           WHERE p.owner=? ORDER BY p.updated DESC,m.id""",
                        (request.cookies.get("ve_profile", "default"),))
                    for title, asset in rows:
                        link = (f' · <a href="/readonly/assets/{escape(asset, quote=True)}">播放已保存的视频</a>'
                                if asset else "")
                        body.append(f"<p>{escape(title)}{link}</p>")
            except sqlite3.Error:
                body.append("<p>此格式需要兼容版本才能显示项目。</p>")
            return screen("只读查看工作区", "".join(body))

        async def media(request):
            with closing(connect(home, "ro")) as db:
                item = db.execute(
                    """SELECT a.project,a.path FROM assets a JOIN projects p ON a.project=p.id
                       WHERE a.id=? AND p.owner=? AND a.kind='video'""",
                    (request.match_info["asset"], request.cookies.get("ve_profile", "default"))).fetchone()
            if not item:
                raise web.HTTPNotFound()
            project = inside(home / "projects", item[0])
            return web.FileResponse(inside(project, item[1]))

        app.router.add_get("/readonly/assets/{asset}", media)
    app.router.add_get("/", page)
    app.router.add_get("/recovery", page)
    return page


MIGRATE_SCRIPT = """<script>
const button = document.querySelector('button');
button.onclick = async () => {
    button.disabled = true;
    const status = document.querySelector('[role=status]');
    status.textContent = '正在备份和迁移，请稍候…';
    try {
        const response = await fetch('/api/recovery/migrate', {
            method: 'POST', headers: {'Content-Type':'application/json'},
            body: JSON.stringify({workspace: button.dataset.workspace})
        });
        if (!response.ok) throw Error(await response.text());
        const result = await response.json();
        status.textContent = result.message;
        if (result.reopen) {
            const timer = setInterval(async () => {
                try {
                    if ((await fetch('/api/profiles')).ok) {
                        clearInterval(timer);
                        location.reload();
                    }
                } catch (error) {}
            }, 600);
        }
    } catch (error) {
        status.textContent = error.message;
        button.disabled = false;
    }
};
</script>"""
