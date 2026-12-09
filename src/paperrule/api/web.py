"""Serve the default multi-specialist studio and optional legacy workbench without exposing private memory."""
import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles


def legacy_bundle_path() -> Path | None:
    source = Path(__file__).resolve()
    candidates = [
        source.parents[1] / "web",
        source.parents[3] / "frontend" / "dist",
    ]
    return next(
        (candidate.resolve() for candidate in candidates if (candidate / "index.html").is_file()),
        None,
    )


def register_web(app: FastAPI, web_root: Path | None = None) -> None:
    if web_root is not None:
        candidates = [web_root]
    elif configured := os.environ.get("PAPERRULE_WEB_ROOT"):
        candidates = [Path(configured).expanduser()]
    else:
        candidates = []

    if candidates:
        bundle = next(
            (candidate.resolve() for candidate in candidates if (candidate / "index.html").is_file()),
            None,
        )
        if bundle is not None:
            app.mount("/", StaticFiles(directory=bundle, html=True), name="workbench")
            return

        @app.get("/", include_in_schema=False)
        def missing_workbench():
            return HTMLResponse(
                "<!doctype html><html lang='zh-CN'><meta charset='utf-8'>"
                "<title>PaperRule 网页尚未构建</title>"
                "<h1>PaperRule 网页尚未构建</h1>"
                "<p>请按照安装指南构建网页，然后重新启动 PaperRule 服务。</p>"
                "<p>你的私有记忆不会因此被更改。</p></html>",
                status_code=503,
            )
        return

    studio_dir = (Path(__file__).resolve().parents[1] / "studio_web").resolve()
    if not (studio_dir / "index.html").is_file():
        @app.get("/", include_in_schema=False)
        def missing_studio():
            return HTMLResponse(
                "<!doctype html><html lang='zh-CN'><meta charset='utf-8'>"
                "<title>PaperRule Studio 静态资源缺失</title>"
                "<h1>PaperRule Studio 静态资源缺失</h1>"
                "<p>请重新安装 PaperRule 包后启动服务。</p></html>",
                status_code=503,
            )
        return

    @app.get("/showcase", include_in_schema=False)
    def studio_showcase():
        return FileResponse(studio_dir / "index.html")

    app.mount("/studio-static", StaticFiles(directory=studio_dir), name="studio_static")

    legacy_bundle = legacy_bundle_path()
    if legacy_bundle is not None:
        @app.get("/legacy", include_in_schema=False)
        def legacy_redirect():
            return RedirectResponse(url="/legacy/", status_code=307)

        app.mount("/legacy", StaticFiles(directory=legacy_bundle, html=True), name="legacy_workbench")
    else:
        @app.get("/legacy", include_in_schema=False)
        @app.get("/legacy/", include_in_schema=False)
        def missing_legacy():
            return HTMLResponse(
                "<!doctype html><html lang='zh-CN'><meta charset='utf-8'>"
                "<title>原版规则工作台尚未构建</title>"
                "<h1>原版规则工作台（/legacy/）尚未构建</h1>"
                "<p>当前默认安装已包含完整的多专家协作台，请返回 <a href='/'>首页工作台</a> 使用。</p>"
                "<p>如需使用原版 React 页面，请在仓库 <code>frontend/</code> 目录执行 "
                "<code>npm ci && npm run build</code> 后重启。</p></html>",
                status_code=503,
            )

    # Mount the default Studio at `/` last so missing API methods resolve cleanly through static fallback.
    app.mount("/", StaticFiles(directory=studio_dir, html=True), name="studio")
