# From a PDF to stored child chunks

The tutorial reads original PDF pages with PyMuPDF, finds section and text boundaries, assigns each child to a parent, and saves its text, offsets, embedding, and keyword index in a new SQLite file. It uses the same section-based splitter and BGE encoder as LearnWithAI. You can give it any unlocked PDF with searchable text. It defaults to reading ten pages.

## 1. Run it on your PDF

From the LearnWithAI checkout in PowerShell, set the path in the example to your own PDF.

~~~powershell
$python = Join-Path $env:LOCALAPPDATA 'LearnWithAI\venv\Scripts\python.exe'
$pdf = 'C:\path\to\your.pdf'
$db = Join-Path $env:LOCALAPPDATA 'LearnWithAI\tutorial\my-first-ten.sqlite'
& $python -X utf8 -B .\chunking_tutorial.py build $pdf --start 1 --pages 10 --output $db
& $python -X utf8 -B .\chunking_tutorial.py inspect $db
& $python -X utf8 -B .\chunking_tutorial.py inspect $db --parent 1
~~~

Use a new output name each time. The build refuses to overwrite a database. Use PDF page numbers counted from 1. For Géron, try **73–82** to watch two headings split one page and **35–44** to watch a long section split across parents. The sample databases from these runs live under the app's local data directory.

On a new installation, start LearnWithAI once to create its Python environment and run [Setup-Retrieval.ps1](Setup-Retrieval.ps1) to obtain the local encoder if it is missing. The tutorial runs in the foreground and needs no running server.

## 2. Follow the indexer

Start in [chunking_tutorial.py](chunking_tutorial.py). The work is divided into three functions so you can follow what changes at each step.

| Function | What happens |
|---|---|
| `read_children()` | Reads the PDF outline and page text. Finds heading offsets in that text, splits each page into section spans, and assigns each resulting child to a parent. |
| `write_index()` | Writes the metadata, original text, layout and BGE vector for each child. Inserts the same child ID as the row ID in FTS5. |
| `show_parents()` | Queries the saved database. Given a parent ID, it reads its children in order and trims overlapping prefixes before printing their text. |

In `read_children()`, a heading can split a page at an offset such as 694. One section gets the text before offset 694. Another section starts at 694. All offsets address the extracted and trimmed page string from `page.get_text().strip()`.

If a span is too long, [the production splitter](retrieval.py) evaluates block, paragraph and sentence ends. It picks an eligible boundary near 320 BGE tokens, with a maximum of 384. It uses the 320-token position if there is no eligible natural break. After a split, the next child starts 48 tokens before the last boundary. Dense embeddings use the section title followed by the child's text.

The tutorial prints decisions while processing the PDF. For pages 73–82, it saved **15 children in six parents**. Page 75 produced two children at `[0, 1493)` and `[1292, 2108)`. They share 201 characters. Both children remain in the index. Reading their parent trims the 201 repeated characters from the second child. When the heading changes partway through page 78, the tutorial starts a new parent even though the seven children accumulated so far use just 1,055 tokens.

For pages 35–44, all 11 children had the same detected title, “Training Supervision.” They formed three parents because of size.

| Parent | Pages in this run | Children | Accumulated tokens |
|---|---|---:|---:|
| 1 | 35–40 | 6 | 936 |
| 2 | 41–43 | 3 | 954 |
| 3 | 44 | 2 | 453 |

On page 41, the next child used 317 tokens. Adding it to the existing 936 would make 1,253, so the child went into a new parent. The budget includes overlap. The printed totals are the sums used for grouping.

## 3. Inspect how the chunks are stored

SQLite keeps one row per child. Group the rows by `parent` to recover the parent. The parent ID starts within the selected range, so tutorial **Parent 1** for the overfitting section corresponds to **Parent 32** in the full Géron index.

Run this query in any SQLite viewer on the tutorial database.

~~~sql
SELECT id AS child, parent, section, page, start, stop, tokens,
       length(body) AS text_characters, length(vec) AS vector_bytes
FROM study_chunks
ORDER BY id;
~~~

A 384-dimensional float32 embedding occupies 1,536 bytes. `body` contains the original substring, and `layout` stores nearby PDF text rectangles as JSON. The tutorial adds `tokens` for inspection and has a smaller `books` table that records the sampled page range. The other child fields and the FTS5 table mirror the app's storage. Here is a keyword lookup against the saved index.

~~~sql
SELECT c.id, c.parent, c.page, substr(c.body, 1, 120) AS preview
FROM chunk_terms
JOIN study_chunks AS c ON c.id = chunk_terms.rowid
WHERE chunk_terms MATCH 'overfitting'
ORDER BY bm25(chunk_terms)
LIMIT 5;
~~~

Section detection depends on the PDF's bookmarks. Missing bookmarks carry the current title forward, and an outline title missing from the text on its bookmarked page falls back to the page start. Scanned pages without a usable text layer are skipped. The trace shows how these rules affected the result.
