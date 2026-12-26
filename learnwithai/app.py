import asyncio
import json
import re
import secrets
import subprocess
import threading
from contextlib import asynccontextmanager, closing
from pathlib import Path
from typing import Literal
from urllib.parse import quote

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import (
    ai_artifacts,
    catalog,
    model_catalog,
    research,
    retrieval,
    study_exports,
    wiki,
)
from . import library as lib
from .config import settings
from .providers import (
    Failure,
    claude,
    claude_route,
    codex,
    codex_check,
    enabled_providers,
    llama,
)

assets = Path(__file__).parent / "static"
active = {}
lock = threading.Lock()


@asynccontextmanager
async def lifespan(app):
    lib.setup()
    retrieval.setup()
    catalog.setup()
    research.setup()
    wiki.setup()
    catalog.stop.clear()
    index_worker = threading.Thread(
        target=catalog.worker, name="PDF indexing", daemon=True
    )
    index_worker.start()
    yield
    catalog.stop.set()
    catalog.wake.set()
    index_worker.join(timeout=8)
    for j in list(active.values()):
        j.cancel.set()
    llama.stop()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def guard(request, call_next):
    if request.method != "GET" and (
        request.headers.get("x-study") != "1"
        or request.headers.get("origin", str(request.base_url).rstrip("/"))
        != str(request.base_url).rstrip("/")
    ):
        return Response(status_code=403)
    response = await call_next(request)
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' blob:; frame-ancestors 'none'; object-src 'none'; base-uri 'none'"
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])


@app.exception_handler(Failure)
async def failed(request, exc):
    return JSONResponse({"detail": str(exc)}, status_code=400)


class Job:
    def __init__(self, message):
        self.message = message
        self.cancel = threading.Event()
        self.state = "working"
        self.result = None
        self.parts = []  # answer text received so far

    def check(self):
        if self.cancel.is_set():
            raise Failure("Cancelled")

    def write(self, text):
        self.parts.append(text)

    def run(self, work):
        try:
            self.result = work(self)
            self.state = "done"
        except Exception as e:  # noqa: BLE001 - never return provider logs to the browser
            if isinstance(e, Failure):
                self.message = str(e)
            elif isinstance(e, httpx.HTTPError):
                self.message = "Connection failed · Check the loopback port, start llama.cpp and retry."
            elif isinstance(e, lib.pymupdf.FileDataError):
                self.message = "Unreadable PDF · Verify the file and try another."
            else:
                self.message = f"{type(e).__name__} · Check paths, provider configuration and file format."
            self.state = "error"


def submit(message, work):
    with lock:
        if any(j.state == "working" for j in active.values()):
            raise Failure("Another job is running. Wait or cancel it first.")
        if len(active) > 30:
            del active[next(iter(active))]
        key = secrets.token_hex(12)
        job = active[key] = Job(message)
        threading.Thread(target=job.run, args=(work,), daemon=True).start()
        return {"id": key}


@app.get("/api/jobs/{key}")
@app.post("/api/jobs/{key}/cancel")
def poll(key: str, request: Request):
    job = active.get(key)
    if not job:
        raise Failure("Job ended or app restarted. Reload to see saved answers.")
    if request.method == "POST":
        job.cancel.set()
    return {"state": job.state, "message": job.message, "result": job.result}


@app.get("/api/jobs/{key}/stream")
async def stream(key: str):
    """Send the answer text as server-sent events while the job produces it.

    This only previews text. The saved answer and any error come from poll().
    """
    job = active.get(key)
    if not job:
        raise Failure("Job ended or app restarted. Reload to see saved answers.")

    async def events():
        sent = 0
        while True:
            # Read the state before the text, so the last pieces are never missed.
            finished = job.state != "working"
            ready = len(job.parts)
            if ready > sent:
                yield "data: " + json.dumps("".join(job.parts[sent:ready])) + "\n\n"
                sent = ready
            if finished:
                yield "event: end\ndata: {}\n\n"
                return
            await asyncio.sleep(0.05)

    return StreamingResponse(events(), media_type="text/event-stream")


def rows(sql, *params):
    with closing(lib.db()) as c:
        return [dict(row) for row in c.execute(sql, params)]


def write(sql, *params):
    with closing(lib.db()) as c, c:
        return c.execute(sql, params).lastrowid


class Local(BaseModel):
    port: int = Field(8080, ge=1024, le=65535)
    exe: str = ""
    gguf: str = ""
    context: int = Field(4096, ge=512, le=131072)


def local():
    saved = rows("SELECT value FROM prefs WHERE name='local'")
    configured = settings().providers.llama.model_dump(
        exclude={"enabled"}, exclude_none=True
    )
    previous = json.loads(saved[0]["value"]) if saved else {}
    return Local.model_validate({**previous, **configured})


def require_enabled(provider):
    if (
        provider in ("codex", "claude", "llama")
        and not enabled_providers(local())[provider]
    ):
        raise Failure(
            f"Provider unavailable · Configure {provider} in config.toml or use manual handoff."
        )


@app.get("/api/state")
def state():
    return {
        "books": [
            {**row, "available": lib.edition_available(row)}
            for row in rows("SELECT * FROM books")
        ],
        "topics": rows("SELECT id,title FROM topics ORDER BY updated DESC,id DESC"),
        "profiles": {
            p["name"][2:]: json.loads(p["value"])
            for p in rows("SELECT * FROM prefs WHERE name LIKE 'p:%'")
        },
        "local": local(),
        "managed": llama.running(),
        "providers": enabled_providers(local()),
        "default_provider": settings().default_provider,
        "claude_transport": claude_route(),
    }


@app.get("/api/llama/context")
def llama_context():
    return {"n_ctx": llama.context(local().port)}


@app.get("/api/check")
def check():
    status = {}
    enabled = enabled_providers(local())
    for name, probe in [("codex", codex_check), ("claude", claude)]:
        if not enabled[name]:
            status[name] = "Unavailable · Check config.toml or use manual handoff."
            continue
        try:
            info = probe()
            status[name] = (
                info if name == "claude" else "ChatGPT sign-in verified · read-only"
            )
        except Failure as e:
            status[name] = str(e)
        except (OSError, ValueError, TimeoutError, subprocess.SubprocessError):
            status[name] = "Unable to verify login · Use manual handoff."
    return status


@app.post("/api/local/{action}")
def server(action: Literal["save", "start", "stop", "connect"], config: Local):
    if settings().providers.llama.enabled is False:
        require_enabled("llama")
    # Explicit TOML values also govern any action initiated in Connections.
    overrides = settings().providers.llama.model_dump(
        exclude={"enabled"}, exclude_none=True
    )
    config = Local.model_validate({**config.model_dump(), **overrides})
    if action == "stop":
        return submit("Stopping managed server", lambda j: llama.stop())
    if llama.running() and config.port != llama.port:
        raise Failure("Stop the managed server before changing port.")
    write("INSERT OR REPLACE INTO prefs VALUES('local',?)", config.model_dump_json())
    if action == "save":
        return {}
    return submit(
        "Checking llama.cpp",
        lambda j: (
            llama.start(config, j) if action == "start" else llama.inspect(config.port)
        ),
    )


@app.get("/api/files")
def files(folder: str = ""):
    path = (lib.ROOT / folder).resolve()
    if not path.is_relative_to(lib.ROOT) or not path.is_dir():
        raise Failure("Choose a folder inside the configured books directory.")
    return [
        {
            "name": p.name,
            "folder": p.is_dir(),
            "path": p.relative_to(lib.ROOT).as_posix(),
        }
        for p in path.iterdir()
        if p.is_dir() or p.suffix.lower() == ".pdf"
    ]


class Selection(BaseModel):
    path: str


@app.post("/api/index")
def index(selection: Selection):
    return submit("Opening PDF", lambda j: lib.index(selection.path, j))


class CatalogSelection(BaseModel):
    folder: str = ""
    full: bool = False
    limit: int = Field(5, ge=1, le=10)


@app.get("/api/catalog")
def catalog_status():
    return catalog.status()


@app.post("/api/catalog/scan")
def queue_catalog(data: CatalogSelection):
    return submit(
        "Scanning selected folder",
        lambda job: catalog.scan(data.folder, data.full, data.limit, job),
    )


@app.post("/api/catalog/control/{action}")
def control_catalog(action: Literal["pause", "resume"]):
    return catalog.control(action)


@app.get("/api/page/{book}/{page}")
def page(book: int, page: int):
    png, label = lib.render(book, page)
    return Response(
        png, media_type="image/png", headers={"X-Page-Label": json.dumps(label)}
    )


class Topic(BaseModel):
    title: str = Field(min_length=1, max_length=150)
    goal: str = ""
    decisions: str = ""
    questions: str = ""
    constraints_text: str = ""


@app.post("/api/topics")
def create(data: Topic):
    return {
        "id": write(
            """INSERT INTO topics(title,goal,decisions,questions,constraints_text)
                           VALUES(?,?,?,?,?)""",
            *data.model_dump().values(),
        )
    }


@app.put("/api/topics/{key}")
def update(key: int, data: Topic):
    write(
        """UPDATE topics SET title=?,goal=?,decisions=?,questions=?,constraints_text=?,
             updated=CURRENT_TIMESTAMP WHERE id=?""",
        *data.model_dump().values(),
        key,
    )
    return {}


@app.delete("/api/topics/{key}")
def delete_topic(key: int):
    """Remove a topic and everything stored for it. Notes already written to
    the Second Brain folder are files of their own and stay."""
    topic(key)
    with closing(lib.db()) as c, c:
        for table in ("turns", "artifacts", "web_sources", "wiki_drafts"):
            c.execute(f"DELETE FROM {table} WHERE topic=?", (key,))
        c.execute("DELETE FROM topics WHERE id=?", (key,))
    return {}


@app.delete("/api/turns/{key}")
def delete_turn(key: int):
    with closing(lib.db()) as c, c:
        # Saved files stay. Unlinked, because SQLite may give the id out again.
        c.execute("UPDATE artifacts SET turn_id=NULL WHERE turn_id=?", (key,))
        if not c.execute("DELETE FROM turns WHERE id=?", (key,)).rowcount:
            raise Failure("That message is already gone.")
    return {}


@app.get("/api/topics/{key}")
def topic(key: int):
    found = rows("SELECT * FROM topics WHERE id=?", key)
    if not found:
        raise Failure("Topic missing. Select another topic.")
    history = rows("SELECT * FROM turns WHERE topic=? ORDER BY id", key)
    for turn in history:
        for field in ("requested", "confirmed", "refs"):
            turn[field] = json.loads(turn[field])
    return dict(
        **found[0],
        history=history,
        web_sources=research.sources(key),
        artifacts=rows("SELECT * FROM artifacts WHERE topic=? ORDER BY id DESC", key),
    )


class Artifact(BaseModel):
    name: str = Field(min_length=1, max_length=150)
    content: str = Field(min_length=1)
    turn_id: int | None = None


@app.post("/api/topics/{key}/artifacts")
def artifact(key: int, item: Artifact):
    topic(key)
    return {
        "id": write(
            "INSERT INTO artifacts(topic,name,content,turn_id) VALUES(?,?,?,?)",
            key,
            item.name,
            item.content,
            item.turn_id,
        )
    }


class Query(BaseModel):
    question: str = Field(min_length=1, max_length=6000)
    # Words to search with, when a follow-up question is too thin on its own.
    search_question: str = Field("", max_length=12000)
    book: int | None = None
    additional_books: list[int] = Field(default_factory=list, max_length=30)
    mode: Literal["pages", "keyword", "semantic", "hybrid", "reranked"] = "pages"
    variant: Literal["structure", "semantic"] = "structure"
    top_k: int = Field(3, ge=1, le=20, strict=True)
    passage_length: int = Field(900, ge=100, le=4000, strict=True)


@app.post("/api/search")
def search(data: Query):
    if data.mode != "pages":
        return retrieval.search(
            [data.book, *data.additional_books] if data.book else [],
            data.search_question or data.question,
            data.top_k,
            data.passage_length,
            data.mode,
            data.variant,
        )
    if data.additional_books:
        raise Failure(
            "Choose chunk keyword, semantic or hybrid search for multiple books."
        )
    return (
        lib.search(
            data.book,
            data.search_question or data.question,
            data.top_k,
            data.passage_length,
        )
        if data.book
        else []
    )


@app.get("/api/retrieval")
def retrieval_status():
    return rows("SELECT book,variant,chunks,seconds FROM retrieval_builds")


@app.post("/api/retrieval/{book}/build/{variant}")
def build_index(book: int, variant: Literal["structure", "semantic"]):
    return submit(
        "Building retrieval index", lambda j: retrieval.build(book, variant, j)
    )


@app.get("/api/context/{chunk}")
def parent_context(chunk: int):
    return retrieval.context(chunk)


@app.get("/api/layout/{book}/{page}")
def inspect_layout(book: int, page: int):
    return retrieval.inspect_layout(book, page)


class Profile(BaseModel):
    provider: Literal["extract", "codex", "llama", "claude", "manual", "claude_manual"]
    settings: dict = {}

    def options(self):
        allowed = {
            "claude": {"model", "effort"},
            "codex": {"model", "effort", "research"},
            "llama": {"model", "temperature", "max_tokens"},
        }
        s = self.settings.copy()
        if s.keys() - allowed.get(self.provider, set()):
            raise Failure("Unsupported settings for this provider.")
        # ChatGPT shows a display name, while Codex exec expects a model ID.
        # Normalize the verified Sol name without guessing IDs for other models.
        if self.provider == "codex" and isinstance(s.get("model"), str):
            supplied_model = s["model"].strip()
            if " ".join(supplied_model.casefold().split()) in (
                "gpt-6.2 sol",
                "gpt-6.2-sol",
            ):
                supplied_model = "gpt-6.2-sol"
            s["model"] = supplied_model
        model_pattern = r"[a-zA-Z0-9_/][\w.:/+-]{0,300}"
        if self.provider == "claude":
            # Claude's catalog can include a documented context-window suffix.
            model_pattern += r"(?:\[1m\])?"
        if "model" in s and (
            not isinstance(s["model"], str)
            or not re.fullmatch(model_pattern, s["model"])
        ):
            if self.provider == "codex":
                raise Failure(
                    "Enter a Codex model ID such as gpt-6.2-sol, or clear the field for the default."
                )
            raise Failure("Invalid model ID.")
        if "effort" in s and s["effort"] not in ("low", "medium", "high", "xhigh"):
            raise Failure("Unsupported reasoning effort.")
        if "research" in s and type(s["research"]) is not bool:
            raise Failure("Invalid research selection.")
        if "temperature" in s and (
            type(s["temperature"]) not in (int, float) or not 0 <= s["temperature"] <= 2
        ):
            raise Failure("Temperature must be between 0 and 2.")
        if "max_tokens" in s and (
            type(s["max_tokens"]) is not int or not 1 <= s["max_tokens"] <= 32768
        ):
            raise Failure("Output limit must be 1–32768.")
        return s


@app.get("/api/models/{provider}")
def list_provider_models(provider: Literal["codex", "claude"]):
    require_enabled(provider)
    discover = (
        model_catalog.codex_models
        if provider == "codex"
        else model_catalog.claude_models
    )
    try:
        return {"models": discover()}
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise Failure(
            "Could not refresh the CLI model catalog. Check sign-in or enter an exact ID."
        ) from error


@app.post("/api/settings/validate")
def validate_settings(data: Profile):
    return data.options()


@app.post("/api/profile/{name}")
def profile(name: str, data: Profile):
    normalized = data.model_copy(update={"settings": data.options()})
    write(
        "INSERT OR REPLACE INTO prefs VALUES(?,?)",
        "p:" + name,
        normalized.model_dump_json(),
    )
    return {}


class SourceSpan(BaseModel):
    chunk: int
    start: int
    end: int


class Turn(Profile, Query):
    artifact_kind: ai_artifacts.ArtifactKind | None = None
    source_mode: Literal["books", "web", "both"] = "books"
    web_ids: list[int] = Field(default_factory=list, max_length=30)
    brief: str = Field(min_length=1, max_length=60000)
    # An edited question takes the old message's place once it is answered.
    replaces: int | None = None
    response: str = Field("", max_length=120000)
    pages: list[int] = Field(default_factory=list, max_length=20)
    spans: list[SourceSpan] = Field(default_factory=list, max_length=150)


@app.post("/api/topics/{key}/ask")
def ask(key: int, data: Turn, request: Request):
    title = topic(key)["title"]
    base_url = str(request.base_url).rstrip("/")
    require_enabled(data.provider)
    if data.artifact_kind and data.provider == "extract":
        raise Failure(
            "Choose a model provider or manual handoff to create an AI artifact."
        )
    options = data.options()
    # New composer turns use reviewed web sources from the research panel.
    # Older callers can still request the documented Codex web mode.
    provider_options = dict(options)
    if "source_mode" in data.model_fields_set:
        provider_options.pop("research", None)
    if data.source_mode == "web" and (data.pages or data.spans):
        raise Failure("Book passages are unavailable in Web mode.")
    if data.source_mode == "books" and data.web_ids:
        raise Failure("Choose Web or Books + Web to attach web sources.")
    if data.source_mode == "web":
        refs = []
    elif data.mode != "pages":
        refs = retrieval.resolve(
            data.spans, [data.book, *data.additional_books], data.brief
        )
    else:
        refs = [
            r
            for r in search(data)
            if r["page"] in data.pages and r["text"] in data.brief
        ]
    if data.mode == "pages" and set(data.pages) != {r["page"] for r in refs}:
        raise Failure(
            "The selected sources changed. Reopen the brief and check the passages."
        )
    refs += research.resolve(key, data.web_ids, data.brief)

    def run(job):
        job.check()
        if data.provider == "extract":
            if not refs:
                raise Failure(
                    "No matching excerpt · Select an indexed PDF and keep one full excerpt."
                )
            answer = "\n\n".join(r["text"] for r in refs)
            confirmed = {"method": "Verbatim source excerpts"}
        elif data.provider in ("manual", "claude_manual"):
            if not data.response.strip():
                raise Failure("Paste a response first.")
            answer, confirmed = (
                data.response,
                {"method": "Manual import · provider unverified"},
            )
        elif data.provider == "claude":
            answer, confirmed = claude(data.brief, options, job.cancel, job.write)
        elif data.provider == "codex":
            answer, confirmed = codex(data.brief, provider_options, job.cancel)
            if "source_mode" in data.model_fields_set:
                confirmed["web_search"] = "disabled; reviewed sources only"
        else:
            local_options = dict(options)
            schema = ai_artifacts.DIAGRAM_SCHEMAS.get(data.artifact_kind)
            if schema:
                # llama.cpp can constrain diagram output to our data shape while sampling.
                local_options["response_format"] = {
                    "type": "json_schema",
                    "schema": schema.model_json_schema(),
                }
            answer, confirmed = asyncio.run(
                llama.ask(
                    local().port, data.brief, local_options, job.cancel, job.write
                )
            )
        artifact_file = None
        if data.artifact_kind:
            name, content, answer = ai_artifacts.build(
                data.artifact_kind, title, answer, refs, base_url
            )
            artifact_file = (name, content)
        job.check()
        # Commit the answer and its artifact together so a retry cannot leave an orphan file.
        with closing(lib.db()) as c, c:
            if not c.execute("SELECT 1 FROM topics WHERE id=?", (key,)).fetchone():
                raise Failure("This topic was deleted. Nothing was saved.")
            values = (
                data.question,
                data.brief,
                answer,
                data.provider,
                json.dumps(options),
                json.dumps(confirmed),
                json.dumps(refs),
            )
            turn = None
            if data.replaces:
                changed = c.execute(
                    """UPDATE turns SET question=?,brief=?,answer=?,provider=?,requested=?,
                         confirmed=?,refs=?,created=CURRENT_TIMESTAMP
                         WHERE id=? AND topic=?""",
                    (*values, data.replaces, key),
                )
                if changed.rowcount:
                    turn = data.replaces
                    c.execute(
                        "UPDATE artifacts SET turn_id=NULL WHERE turn_id=?", (turn,)
                    )
            if turn is None:
                turn = c.execute(
                    """INSERT INTO turns(topic,question,brief,answer,provider,requested,
                         confirmed,refs) VALUES(?,?,?,?,?,?,?,?)""",
                    (key, *values),
                ).lastrowid
            result = {"turn": turn}
            if artifact_file:
                result["artifact"] = c.execute(
                    "INSERT INTO artifacts(topic,name,content,turn_id) VALUES(?,?,?,?)",
                    (key, *artifact_file, turn),
                ).lastrowid
            c.execute("UPDATE topics SET updated=CURRENT_TIMESTAMP WHERE id=?", (key,))
        return result

    return submit("Waiting for " + data.provider, run)


class PaperQuery(BaseModel):
    query: str = Field(min_length=2, max_length=500)


class UrlQuery(BaseModel):
    url: str = Field(max_length=2000)
    query: str = Field("", max_length=600)


class WebSource(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    url: str = Field(max_length=2000)
    passage: str = Field(min_length=1, max_length=4000)
    kind: Literal["URL excerpt", "Crossref abstract", "Manually pasted"]


@app.post("/api/research/papers")
def discover_papers(data: PaperQuery):
    return research.search_papers(data.query)


@app.post("/api/research/preview")
def preview_source(data: UrlQuery):
    return research.preview(data.url, data.query)


@app.post("/api/topics/{key}/web")
def save_source(key: int, data: WebSource):
    topic(key)
    return {"id": research.add(key, **data.model_dump())}


class DraftRequest(BaseModel):
    kind: Literal["concept", "paper", "book", "docs", "map"]
    title: str = Field(min_length=1, max_length=120)
    related: list[str] = Field(default_factory=list, max_length=20)
    artifact_id: int | None = None


class DraftEdit(BaseModel):
    text: str = Field(min_length=1, max_length=250000)
    reviewed_diff: str = ""


@app.get("/api/wiki/index")
def note_index():
    return wiki.link_index()


@app.post("/api/topics/{key}/wiki")
def create_wiki_draft(key: int, data: DraftRequest):
    study_topic = topic(key)
    artifact_text = None
    if data.artifact_id is not None:
        item = next(
            (
                item
                for item in study_topic["artifacts"]
                if item["id"] == data.artifact_id
            ),
            None,
        )
        if item is None or not item["name"].lower().endswith(".md"):
            raise Failure("Choose a Markdown artifact from this topic.")
        artifact_text = item["content"]
    return wiki.create(
        study_topic, data.kind, data.title, data.related, artifact_text=artifact_text
    )


@app.get("/api/topics/{key}/wiki")
def list_wiki_drafts(key: int):
    return rows(
        "SELECT id,target,inbox,applied FROM wiki_drafts WHERE topic=? ORDER BY id DESC",
        key,
    )


@app.get("/api/wiki/{key}")
def read_wiki_draft(key: int):
    return wiki.get(key)


@app.post("/api/wiki/{key}/review")
def review_wiki_edit(key: int, data: DraftEdit):
    return wiki.review(key, data.text)


@app.post("/api/wiki/{key}/apply")
def apply_wiki_edit(key: int, data: DraftEdit):
    return wiki.apply(key, data.text, data.reviewed_diff)


def download(data, name, mime):
    return Response(
        data,
        media_type=mime,
        headers={
            "Content-Disposition": "attachment; filename*=UTF-8''"
            + quote(name, safe="")
        },
    )


@app.get("/api/topics/{key}/export/{kind}")
def export_study(
    key: int, kind: Literal["markdown", "html", "mind-map", "diagram"], request: Request
):
    data = topic(key)
    title = study_exports.safe_name(data["title"])
    if kind == "markdown":
        return download(
            study_exports.markdown_note(data, str(request.base_url).rstrip("/")),
            title + ".md",
            "text/markdown",
        )
    if kind == "html":
        return download(
            study_exports.html_note(data, str(request.base_url).rstrip("/")),
            title + ".html",
            "text/html",
        )
    return download(
        study_exports.diagram(data, kind), title + "-" + kind + ".svg", "image/svg+xml"
    )


class ChartRequest(BaseModel):
    csv_text: str = Field(max_length=16000)
    illustrative: bool


@app.post("/api/topics/{key}/chart")
def create_chart(key: int, data: ChartRequest):
    topic(key)
    drawing = study_exports.chart(data.csv_text, data.illustrative)
    with closing(lib.db()) as db, db:
        db.executemany(
            "INSERT INTO artifacts(topic,name,content) VALUES(?,?,?)",
            [
                (key, "Study chart.svg", drawing),
                (key, "Chart data.csv", data.csv_text),
            ],
        )
    return {}


class ProjectFile(BaseModel):
    path: str = Field(min_length=1, max_length=180)
    content: str = Field(max_length=250000)


class ProjectRequest(BaseModel):
    files: list[ProjectFile] = Field(min_length=1, max_length=30)
    setup: str = Field(min_length=1, max_length=10000)
    inputs: str = Field(min_length=1, max_length=10000)
    outputs: str = Field(min_length=1, max_length=10000)
    validation: str = Field(min_length=1, max_length=10000)


@app.post("/api/topics/{key}/project")
def export_project(key: int, data: ProjectRequest):
    info = topic(key)
    bundle = study_exports.project_zip(
        info["title"],
        data.files,
        data.setup,
        data.inputs,
        data.outputs,
        data.validation,
    )
    write(
        "INSERT INTO artifacts(topic,name,content) VALUES(?,?,?)",
        key,
        "Project export record",
        "Environment: Windows LearnWithAI\nFiles packaged: "
        + ", ".join(f.path for f in data.files)
        + "\nExecution: packaging and path validation only. No setup commands or generated code were run.",
    )
    return download(
        bundle,
        study_exports.safe_name(info["title"]) + "-project.zip",
        "application/zip",
    )


@app.get("/")
def home():
    return FileResponse(assets / "index.html")


app.mount("/static", StaticFiles(directory=assets), name="static")
