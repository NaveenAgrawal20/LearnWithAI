# Géron retrieval evaluation

Thirty fixed questions from the early chapters of the indexed Géron PDF. Each has one reference section expressed as an inclusive PDF page range. A hit means at least one of the first five passages came from that range. MRR@5 averages the reciprocal position of the first hit, assigning zero for a miss. These are section-level proxies. Other sections may also answer the question. The evaluation does not establish accuracy of model-generated explanations.

| Method | Top 1 | Top 5 | MRR@5 | Median local search |
| --- | ---: | ---: | ---: | ---: |
| Original page BM25 and substring coverage, frozen before edits | 10 | 23 | .496 | 12.7 ms |
| Page BM25 and corrected whole-word coverage | 11 | 23 | .514 | 32.7 ms |
| Structured chunks and keyword search | 18 | 25 | .700 | 31.7 ms |
| Structured chunks and dense search | 21 | 28 | .811 | 53.5 ms |
| Structured chunks and hybrid search | 23 | 27 | .818 | 68.4 ms |
| Structured chunks and hybrid with reranking | 24 | 26 | .828 | 1,120 ms |
| Semantic chunk boundaries and hybrid search | 23 | 27 | .818 | 69.0 ms |
| Semantic chunk boundaries and hybrid with reranking | 23 | 26 | .807 | 1,053 ms |

Measured in the Python retrieval path on the Ryzen 7 4800H. Times include database reads and model inference where applicable. Browser rendering and answer generation are separate. Each method used five results capped at 900 characters. Timing used one pass in a fixed order, so cold loads, OS caching and other PC activity can affect individual results.

## Concrete outcomes

- For the stochastic-gradient update question the original first result was PDF page 542. Hybrid placed pages 252, 253 and 251 first, within the designated section.
- For the Lasso sparsity question hybrid moved page 275 from second to first.
- For the question about memorizing examples and failing on unseen cases, both the original and hybrid searches missed the designated pages 73–77. Dense scores should be interpreted with the source text in view.

## Implemented settings

The original page index is retained. The structured variant uses PDF outline headings, block ends and sentence or paragraph boundaries, falling back to tokenizer offsets. Child spans stay on one page, target 320 tokens, allow up to 384, and overlap by 48 when splitting a long span. Parents group adjacent children within one detected section up to about 1,200 tokens and can cross pages. Original text is addressed by book, PDF page and character offsets. The semantic variant chooses a relatively weak adjacent semantic match among eligible boundaries in long spans.

CPU inference uses quantized BGE-small-en-v1.5 with normalized 384-dimensional CLS embeddings. Search compares a query against all child vectors of the selected books. Hybrid pools up to 20 keyword and 20 dense candidates using reciprocal rank fusion with constant 60. Overlapping results are suppressed. Optional MS MARCO MiniLM reranking scores the first 12 fused candidates, or up to 20 for a larger final Top-K.

| Index built on this PC | Chunks | Build time |
| --- | ---: | ---: |
| Structure | 2,115 | 189 s |
| Semantic boundaries | 2,122 | 333 s |

All 4,237 stored spans were checked against freshly extracted text on their original PDF pages. Page 57 yielded an eight-row grid, page 74 a figure and image, and page 237 equation candidates. Region detection uses PDF text, font information, graphics metadata and table geometry. The reader preserves the visual crop for checking notation and cell boundaries. Image interpretation, mathematical transcription and OCR remain limitations.

Multi-book isolation, colliding page numbers, saving selected passages and invalid scope were tested with temporary PDFs. A separate two-PDF test used the downloaded models and real cross-encoder inference. Only Géron was indexed from the personal book collection.

## Repeating the comparison

Run from the checkout in PowerShell. Detailed question-by-question JSON files are saved under the local LearnWithAI data directory. The original column reads the snapshot captured before correcting substring coverage.

```powershell
& "$env:LOCALAPPDATA\LearnWithAI\venv\Scripts\python.exe" benchmark.py original pages keyword_structure semantic_structure hybrid_structure reranked_structure hybrid_semantic reranked_semantic
```
