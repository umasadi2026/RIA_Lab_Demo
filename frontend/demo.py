"""Run from the project root with python -m frontend.demo. Disposable sessions only."""
from pathlib import Path
from tempfile import mkdtemp

import uvicorn
from starlette.applications import Starlette
from starlette.responses import FileResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from backend import api


if __name__ == "__main__":
    dist = Path(__file__).resolve().parent / "dist"
    api._PARENT = Path(mkdtemp(prefix="wp13d-", dir=api._PARENT)).resolve()
    api._store(True)
    print("Disposable directory:", api._PARENT.name, flush=True)
    app = Starlette(routes=[
        Route("/", lambda request: FileResponse(dist / "index.html")),
        Mount("/assets", StaticFiles(directory=dist / "assets")),
        Mount("/", app=api.app),
    ])
    uvicorn.run(app, host="127.0.0.1", port=8130, proxy_headers=False)
