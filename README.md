# LearnWithAI

LearnWithAI is a local study desk for PDFs, research, notes and reviewed AI conversations. Python 3.11 or later is required. Book excerpts, manual handoff, citations, and exports work with the base install.

## Install the wheel

In PowerShell, with the wheel in the current directory and an active virtual environment:

~~~powershell
python -m pip install .\learnwithai-0.1.0-py3-none-any.whl
learnwithai
~~~

Open [127.0.0.1:8765](http://127.0.0.1:8765/). Use learnwithai --port 8766 to choose another loopback port. Press Ctrl+C to stop the app.

From a Git checkout on Windows, run the supplied launcher from the checkout directory. It creates the same local environment used by earlier versions.

~~~powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Start.ps1
~~~

On macOS or Linux, install the wheel in an active virtual environment with python -m pip install ./learnwithai-0.1.0-py3-none-any.whl and run learnwithai. Only the Windows runtime has been tested on the original development PC.

## Choose which providers appear

Run learnwithai --init-config to create an editable TOML template. The command prints its path. Edit it and restart the app. Use learnwithai --config ./study.toml to run with a different configuration. Relative paths in the paths section are resolved next to the TOML file.

| What you have | Configuration and workflow |
| --- | --- |
| ChatGPT or Claude in the browser | Set all optional providers to false and select **Manual handoff**. Copy the reviewed question to your browser and paste the reply back. |
| Codex CLI with ChatGPT sign-in | Configure providers.codex.enabled = true and run codex login through your own terminal if needed. Choose **Codex** in the app. |
| Claude Code CLI | Set providers.claude.enabled = true. Use transport = "native" for a regular installation. Use transport = "wsl" with a distro and Linux executable if needed. |
| Existing local model server | Set providers.llama.enabled = true and its port. **Connect** checks the local OpenAI-style /v1/models route. The chat integration uses /v1/chat/completions. |
| No AI provider | Set all optional providers to false. **Book excerpts** still indexes and searches PDFs. You can read and cite passages, save notes, and use exports. |

For example, this configuration uses Codex only and opens books from another directory.

~~~toml
default_provider = "codex"

[paths]
books_dir = "D:/Study/Books"
wiki_dir = "D:/Study/Notes"

[providers.codex]
enabled = true

[providers.claude]
enabled = false

[providers.llama]
enabled = false
~~~

Use enabled = "auto" to show an optional provider when the app detects its executable or local settings. Set executable to a full path if Codex or Claude Code is outside PATH. Settings live under %LOCALAPPDATA%/LearnWithAI by default on Windows and under $XDG_DATA_HOME/learnwithai or ~/.local/share/learnwithai on other systems. The working database, drafts, and model weights belong in the local data directory, outside the Git checkout.

Install hybrid retrieval with python -m pip install "./learnwithai-0.1.0-py3-none-any.whl[retrieval]" and provision the two local models using Setup-Retrieval.ps1 from the Git checkout if you need embedding search. Page search needs only the base install. [Release steps](RELEASE.md)

## Study workflow

1. **Book library** lists one folder at a time under `%USERPROFILE%\Documents\books`. Selecting a PDF indexes that one file. Opening a page renders the original file locally. The app displays PDF positions starting at 1 and embedded page labels when present. It cannot infer an unencoded printed folio. Blank or image-only pages may need OCR. Keep the selected file in place. If you replace an edition, index its replacement under another name to preserve the earlier references.
2. **New topic** creates a persistent notebook. **Topic notes** stores goals, constraints, decisions and open questions. Choose a book or **No book** to skip new retrieval. **Book excerpts** saves the checked source texts directly. The other options let a model or manual responder answer.
3. **Review brief** or Ctrl+Enter prepares the context and up to three recent turns. Under **Matching passages** set **Top-K** (1–20, initial default 5 for chunk search and 3 for page search) and **Max characters each** (100–4,000, default 900), then click **Apply**. The limits are remembered per topic in this browser. Use **Retrieval** beside the book picker to choose page search, chunk keyword search, dense search, hybrid search or hybrid with reranking. It can return fewer matches or shorter passages than requested.
4. Use **Settings** beside the provider to change turn parameters. For Codex and Claude Code, the **Model** menu reads the installed, signed-in CLI on open. **Refresh models** requests the list again. The CLI may use its cached or bundled catalog, and availability is confirmed when a turn succeeds. Choose **Provider default** for the current default or **Enter exact model ID…** to use an exact ID or a supported Claude alias. **Profiles** saves named presets. **Turn details** separates requested options from the metadata actually returned. No inference of temperature, context size or reasoning effort when unreported.
5. **Manual handoff** works for any provider. Edit and copy the brief, use your chosen service yourself, then paste the result and select **Import response**. Manual responses have no verified provider identity. Save answers, fenced code or your own notes under **Artifacts**. Code appears as text and never runs in the app.
6. Choose **Books**, **Web** or **Books + Web** beside the composer. For Web or Books + Web, open **Manage web sources**. Search Crossref for papers, preview a selected public HTTPS page or paste a passage. Check the excerpt in **Review brief** before sending. Click a web citation in an answer to see the saved excerpt and open its original URL.

## Local retrieval

Select a primary book and open **Retrieval**. Choose the search method, document-structure or experimental semantic boundaries, and any additional indexed books. **Build selected indexes** builds the chosen variant once per book. **Apply retrieval settings** saves the selection. Géron already has both variants. New books start with page search until their chunk index is built. On a fresh machine run `.\Setup-Retrieval.ps1` to fetch the two pinned ONNX models into the app data directory.

**Ranking details** shows the section, original character offsets, component ranks and scores. **Compare methods** runs the same query and scope through the available methods. **Expand parent context** selects the surrounding parent passages for review. The reader’s **Inspect layout** extracts equation candidates, captions, images and table cells on demand. Expand a region to see its original PDF crop. The benchmark and hardware measurements are in [Retrieval evaluation](RETRIEVAL.md).

## Reviewing a turn

Use the checkboxes, **Only this**, **Select all** or **Clear all**. Editing your context does not change the attached passages. **Preview brief** and **Copy brief** use the same text as the send action. **Question only** clears both history and source attachments. **Rebuild brief** resets edits and selects all matches. Check for earlier quotations in the discussion or a restored older draft before sharing. The 60,000-character ceiling is an app limit. A model may require a shorter brief.

Each passage in review or Sources offers plain text, text with a citation, a Markdown blockquote with a citation and **Open page**. Closing the reader takes you back to your selections. Page links identify supplied material. Check the original for accuracy.

Assistant answers and manual imports render Markdown, highlighted code and KaTeX equations locally. Use $x^2$ or \(...\) inline and $$...$$ or \[...\] for display math. **View Markdown** shows the original. **Copy answer** preserves the original syntax. Book excerpts remain verbatim. The checked-in browser bundle and fonts require no CDN or Node runtime. Developers can rebuild them with npm ci followed by npm run build.

## Library indexing, study exports and projects

- In **Book library → Background indexing**, enter a folder relative to Documents/books and queue a small pilot. Click **Resume** to process its PDFs. The full-folder option unlocks after a completed PDF. Pause preserves the last completed page batch. When the app restarts, queued work resumes if the queue was running. Search across completed page indexes during indexing. Build hybrid indexes separately in **Retrieval**. Scan again after moving, replacing or deleting a PDF. A byte-identical moved edition keeps its book ID when the original is unavailable. New editions receive new IDs and unavailable originals produce a clear reader error.
- **Manage web sources** uses the [public Crossref API](https://www.crossref.org/documentation/retrieve-metadata/rest-api/) for scholarly discovery. Crossref gets the search query you submit. Results without an abstract are discovery metadata. Open a publisher URL or select another primary source for evidence. Import supports public HTTPS HTML and plain text, with manual excerpt entry for PDF, paywalled or JavaScript-only sites. **Review brief** attaches selected evidence independently of the answer provider. Current composer turns keep Codex native browsing off so the exported sources come from the reviewed evidence.
- **Study exports** downloads Markdown and standalone HTML notes, an SVG mind map and an SVG evidence diagram. Offline HTML keeps internal links to saved source excerpts. Opening the original PDF page uses the local reader, and opening a source website uses the internet. **Chart from CSV** saves the SVG and the underlying CSV. Illustrative data is labeled by default.
- Save a code block to the topic, then use **Export example project** to assemble files, a dependency list, setup, expected inputs and outputs, and a validation command. The ZIP includes a README and execution record. Packaging checks paths and runs zero generated commands. Run generated code only after reviewing it and giving explicit approval.

## Local storage and privacy

The SQLite database at `%LOCALAPPDATA%\LearnWithAI\study.sqlite` holds the extracted text, paths, topics, turn briefs, settings, profiles, sources and artifacts. It is unencrypted. Back up the database with the app stopped. Drafts use browser local storage for the current origin. Use the same browser profile and URL for draft recovery. Wait for completion before reloading during a request. The UI handles one active job at a time. Cancellation discards an unfinished response but cannot recall a request already delivered to a provider.

Books stay in their original directory. The library scans only the folder you select and its subfolders. The vault index reads note links on request. Provider briefs contain the material you review. **Study exports** writes an inbox draft on request. It follows the vault’s concept, source and map folders and uses Obsidian wiki links. Review a diff before applying a canonical edit. The wiki index shows outgoing links and backlinks from existing notes. The shared Codex and Claude Code workflow is in `90_codex/LearnWithAI-Workflow.md` in the vault.

## Connections

- **llama.cpp** uses the [server's local HTTP endpoints](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md) at 127.0.0.1. Connect checks an existing port. Start uses the trusted executable, GGUF, context and port from Connections. Use full Windows paths for a native server or absolute Linux paths in the configured WSL distribution. WSL localhost forwarding must work. Stop is available for an app-owned child only. An existing server remains under its original owner's control.
- **Codex** uses [noninteractive exec](https://developers.openai.com/codex/noninteractive/) with [ChatGPT sign-in](https://developers.openai.com/codex/auth/). Use `codex login` if needed. It checks status and flags before each call, filters the environment and [forces ChatGPT authentication](https://developers.openai.com/codex/config-reference/). It uses an isolated temporary directory, ephemeral read-only execution, disabled shell, plugins, hooks and apps, and web search off by default. The reviewed text is stdin. The final answer comes from stdout.
- **Claude Code** uses your configured unmodified native or WSL CLI. Run claude auth login in the environment where the executable is installed. It verifies first-party plan sign-in before opening a session. It uses print mode, an isolated directory, tool restrictions and no session persistence. [Claude Code CLI](https://code.claude.com/docs/en/cli-reference)
- Only use these integrations personally. They invoke supported clients, never read token values or provide OAuth login to third parties. If status, required flags or billing are uncertain, use manual handoff. Subscription limits apply. The app does not buy credits, enable paid usage or change account settings. Check existing [Claude usage credits](https://support.claude.com/en/articles/12429409-manage-usage-credits-for-paid-claude-plans) and [Codex plan limits](https://developers.openai.com/codex/pricing/) independently. CLI system prompts and service metadata are controlled by the provider.

## Verification

Run the regression tests in a development environment with the retrieval and test extras. See [release steps](RELEASE.md) for the commands.
