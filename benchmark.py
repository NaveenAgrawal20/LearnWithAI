"""Book-specific evaluation. Store reports under LOCALAPPDATA, outside the checkout."""

import json
import statistics
import time
from contextlib import closing

from learnwithai import library as lib

# Judgments are PDF section ranges, derived from the printed headings / outline.
CASES = [
    ("What is overfitting?", 73, 77),
    ("Why can training examples be memorized but unseen cases fail?", 73, 77),
    ("What happens when my predictor is too simple?", 78, 78),
    ("How should I choose model hyperparameters?", 80, 82),
    ("What if my development examples come from a different distribution?", 83, 84),
    ("How should I set aside representative unseen housing districts?", 114, 119),
    ("How do I explore geographic patterns in housing prices?", 120, 124),
    ("How do I fill in missing numerical values?", 134, 138),
    ("How do I encode categorical attributes?", 139, 142),
    ("What is feature scaling?", 143, 148),
    ("How does the RBF similarity transformer encode distance?", 146, 151),
    ("How do I chain preprocessing steps?", 156, 160),
    ("How does GridSearchCV work?", 167, 168),
    ("How do confusion matrices count misclassifications?", 191, 195),
    ("What does the precision recall tradeoff mean?", 196, 203),
    ("How do I plot the true positive rate against the false positive rate?", 204, 209),
    ("What is multilabel classification?", 222, 224),
    ("How does the normal equation fit a linear model?", 237, 242),
    ("How does stochastic gradient descent update parameters?", 251, 255),
    ("How does mini batch gradient descent work?", 256, 257),
    ("How are learning curves interpreted?", 263, 270),
    ("How does ridge regression regularize weights?", 271, 274),
    ("Why does lasso produce sparse coefficients?", 275, 278),
    ("How can I stop training when validation error increases?", 280, 283),
    ("How does the CART training algorithm choose splits?", 309, 310),
    ("What are Gini impurity and entropy?", 311, 311),
    ("What is out of bag evaluation?", 339, 340),
    ("How does a random forest estimate feature importance?", 342, 343),
    ("How does gradient boosting fit residual errors?", 350, 354),
    ("What are soft voting and hard voting?", 328, 333),
]


def evaluate(name, search):
    rows = []
    for q, lo, hi in CASES:
        start = time.perf_counter()
        hits = search(q)
        pages = [r["page"] for r in hits]
        rows.append(
            {
                "question": q,
                "target": [lo, hi],
                "pages": pages,
                "rank": next((i for i, p in enumerate(pages, 1) if lo <= p <= hi), 0),
                "ms": round(1000 * (time.perf_counter() - start), 1),
            }
        )
    result = {
        "method": name,
        "questions": len(rows),
        "hits": sum(bool(r["rank"]) for r in rows),
        "mrr": round(
            statistics.mean(1 / r["rank"] if r["rank"] else 0 for r in rows), 3
        ),
        "median_ms": statistics.median(r["ms"] for r in rows),
        "rows": rows,
    }
    (lib.HOME / ("evaluation-" + name + ".json")).write_text(
        json.dumps(result, indent=2)
    )
    print({k: v for k, v in result.items() if k != "rows"}, flush=True)


if __name__ == "__main__":
    import sys

    with closing(lib.db()) as db:
        book = db.execute(
            "select id from books where title like 'Hands-On Machine Learning%'"
        ).fetchone()[0]
    for name in sys.argv[1:]:
        if name == "original":
            frozen = json.loads((lib.HOME / "evaluation-original.json").read_text())
            print({k: v for k, v in frozen.items() if k != "rows"})
            continue
        if name == "pages":
            evaluate(name, lambda q: lib.search(book, q, 5, 900))
        else:
            from learnwithai import retrieval

            mode, variant = name.split("_")
            evaluate(
                name,
                lambda q, m=mode, v=variant: retrieval.search([book], q, 5, 900, m, v),
            )
