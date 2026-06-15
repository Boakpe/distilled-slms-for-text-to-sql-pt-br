"""
Robust Execution Accuracy Calculator for Text-to-SQL Evaluation.

Handles common pitfalls:
  ✓ Different column names / aliases
  ✓ Different column order
  ✓ Different row order (configurable via `order_matters`)
  ✓ Optional extra rows in generated results
  ✓ Floating-point precision / rounding
  ✓ Type coercion (int ↔ float ↔ numeric-string)
  ✓ NULL / None / NaN normalisation
  ✓ Extra columns in generated results
  ✓ Case-insensitive string comparison (configurable)
  ✓ Boolean → numeric coercion
  ✓ Datetime → string fallback
"""

from datetime import date, datetime
from decimal import Decimal

import pandas as pd
import numpy as np
from typing import Any, Dict, List, Optional, Tuple

RELAXED_ROUNDING_ATOL = 5e-3


# ──────────────────────────────────────────────────────────────────────────────
# Value-level helpers
# ──────────────────────────────────────────────────────────────────────────────

def _is_null(val: Any) -> bool:
    """Return True when *val* should be treated as SQL NULL."""
    if val is None:
        return True
    if isinstance(val, float) and (np.isnan(val) or np.isinf(val)):
        return True
    try:                       # catches pd.NaT, pd.NA, …
        if pd.isna(val):
            return True
    except (TypeError, ValueError):
        pass
    if isinstance(val, str) and val.strip().upper() in ("", "NULL", "NONE", "NAN", "NAT"):
        return True
    return False


def _normalize_value(val: Any, case_sensitive: bool = False) -> Any:
    """
    Canonical form so that semantically-equal SQL values become Python-equal.

    NULL variants  → None
    Booleans       → 0.0 / 1.0
    Integers       → float
    Numeric strings→ float
    Other strings  → stripped (+ lowered unless *case_sensitive*)
    Datetimes      → ISO-8601 string
    """
    if _is_null(val):
        return None

    # booleans before int (bool is a subclass of int in Python)
    if isinstance(val, (bool, np.bool_)):
        return float(int(val))

    if isinstance(val, (int, np.integer)):
        return float(val)

    if isinstance(val, (float, np.floating)):
        return float(val)

    if isinstance(val, Decimal):
        return float(val)

    if isinstance(val, str):
        s = val.strip()
        try:
            f = float(s)
            return None if (np.isnan(f) or np.isinf(f)) else f
        except (ValueError, TypeError):
            return s if case_sensitive else s.lower()

    if isinstance(val, (pd.Timestamp, np.datetime64, datetime, date)):
        return str(val)

    return str(val) if case_sensitive else str(val).lower()


def _values_match(v1: Any, v2: Any, rtol: float, atol: float) -> bool:
    """
    Compare two values with tolerance for floats.

    Both ``None`` **and** ``NaN`` are treated as SQL NULL — this is critical
    because pandas may silently convert ``None → NaN`` when storing values
    in a DataFrame column, and IEEE-754 mandates ``NaN != NaN``.
    """
    # ---- unified NULL check (None, NaN, NaT, pd.NA, …) -------------------
    null1 = _is_null(v1)
    null2 = _is_null(v2)
    if null1 and null2:
        return True
    if null1 or null2:
        return False

    # ---- numeric -----------------------------------------------------------
    if isinstance(v1, float) and isinstance(v2, float):
        return bool(np.isclose(v1, v2, rtol=rtol, atol=atol))

    return v1 == v2


def _sort_key(val: Any) -> Tuple:
    """
    Deterministic key for sorting lists that may contain None, NaN,
    and mixed types.  All null variants sort to the front.
    """
    if _is_null(val):
        return (0, 0.0, "")
    if isinstance(val, float):
        return (1, val, "")
    return (2, 0.0, str(val))


def _tuple_sort_key(values: tuple) -> Tuple:
    """Deterministic key for sorting normalized result tuples."""
    return tuple(_sort_key(value) for value in values)


# ──────────────────────────────────────────────────────────────────────────────
# Core calculator
# ──────────────────────────────────────────────────────────────────────────────

class ExecutionAccuracyCalculator:
    """
    Compare the **result DataFrames** of a gold (ground-truth) SQL query
    and a generated (predicted) SQL query.

    Parameters
    ----------
    rtol : float
        Relative tolerance passed to ``numpy.isclose`` for numeric values.
    atol : float
        Absolute tolerance passed to ``numpy.isclose``.
    case_sensitive : bool
        If ``False`` (default), string cell values are compared
        case-insensitively.
    """

    def __init__(
        self,
        rtol: float = 1e-4,
        atol: float = 1e-8,
        case_sensitive: bool = False,
    ) -> None:
        self.rtol = rtol
        self.atol = atol
        self.case_sensitive = case_sensitive

    # ── internal helpers ──────────────────────────────────────────────────

    def _norm(self, val: Any) -> Any:
        return _normalize_value(val, self.case_sensitive)

    def _match(self, v1: Any, v2: Any) -> bool:
        return _values_match(v1, v2, self.rtol, self.atol)

    def _normalize_columns(self, df: pd.DataFrame) -> List[List[Any]]:
        """
        Normalise every cell and return a **list-of-columns**
        (plain Python lists), avoiding any pandas dtype coercion
        that could silently convert ``None`` back to ``NaN``.
        """
        cols: List[List[Any]] = []
        for c in range(df.shape[1]):
            cols.append([self._norm(df.iloc[r, c]) for r in range(len(df))])
        return cols

    # ── tuple-level helpers ───────────────────────────────────────────────

    def _tuples_match(self, t1: tuple, t2: tuple) -> bool:
        if len(t1) != len(t2):
            return False
        return all(self._match(a, b) for a, b in zip(t1, t2))

    def _multiset_match(self, rows1: List[tuple], rows2: List[tuple]) -> bool:
        """True when two multisets of tuples are equal."""
        if len(rows1) != len(rows2):
            return False
        sorted_rows1 = sorted(rows1, key=_tuple_sort_key)
        sorted_rows2 = sorted(rows2, key=_tuple_sort_key)
        for t1, t2 in zip(sorted_rows1, sorted_rows2):
            if not self._tuples_match(t1, t2):
                return False
        return True

    def _multiset_subset(self, rows1: List[tuple], rows2: List[tuple]) -> bool:
        """
        True when *rows1* is a subset of *rows2* as multisets.

        This supports relaxed benchmark rows where the gold result is
        allowed to be a subset of the generated result.
        """
        if len(rows1) > len(rows2):
            return False
        sorted_rows1 = sorted(rows1, key=_tuple_sort_key)
        sorted_rows2 = sorted(rows2, key=_tuple_sort_key)
        i = 0
        j = 0
        while i < len(sorted_rows1) and j < len(sorted_rows2):
            t1 = sorted_rows1[i]
            t2 = sorted_rows2[j]
            if self._tuples_match(t1, t2):
                i += 1
                j += 1
                continue
            if _tuple_sort_key(t2) < _tuple_sort_key(t1):
                j += 1
                continue
            return False
        if i != len(sorted_rows1):
                return False
        return True

    # ── column-mapping machinery ─────────────────────────────────────────

    def _build_candidates_ordered(
        self,
        gold_cols: List[List[Any]],
        gen_cols: List[List[Any]],
        n_rows: int,
        allow_extra_rows: bool,
    ) -> Optional[Dict[int, List[int]]]:
        """
        For every gold column *i*, find generated columns *j* whose values
        match **row-by-row** (positional).

        When *allow_extra_rows* is True, the generated column may contain
        additional trailing values as long as the positional prefix
        matches the gold column.
        """
        cands: Dict[int, List[int]] = {}
        for i, gcol in enumerate(gold_cols):
            cands[i] = []
            for j, pcol in enumerate(gen_cols):
                if len(pcol) < n_rows:
                    continue
                if not allow_extra_rows and len(gcol) != len(pcol):
                    continue
                if all(self._match(gcol[r], pcol[r]) for r in range(n_rows)):
                    cands[i].append(j)
            if not cands[i]:
                return None
        return cands

    def _build_candidates_unordered(
        self,
        gold_cols: List[List[Any]],
        gen_cols: List[List[Any]],
        allow_extra_rows: bool,
    ) -> Optional[Dict[int, List[int]]]:
        """
        Pre-filter: gold col *i* can map to gen col *j* only when their
        value multisets match (or are a valid subset in relaxed mode).
        """
        cands: Dict[int, List[int]] = {}
        for i, gcol in enumerate(gold_cols):
            cands[i] = []
            for j, pcol in enumerate(gen_cols):
                if allow_extra_rows:
                    matches = self._multiset_subset(
                        [(value,) for value in gcol],
                        [(value,) for value in pcol],
                    )
                else:
                    gv = sorted(gcol, key=_sort_key)
                    pv = sorted(pcol, key=_sort_key)
                    matches = len(gv) == len(pv) and all(
                        self._match(a, b) for a, b in zip(gv, pv)
                    )
                if matches:
                    cands[i].append(j)
            if not cands[i]:
                return None
        return cands

    def _find_mapping(
        self,
        cands: Dict[int, List[int]],
        n_gold: int,
        verify_fn=None,
    ) -> Optional[Dict[int, int]]:
        """
        Backtracking search for a **1-to-1** gold → gen column assignment.

        *verify_fn*, if given, is called with the complete mapping dict
        and must return True for the assignment to be accepted (used for
        row-level multiset verification in the unordered case).
        """
        mapping: Dict[int, int] = {}
        used: set = set()

        def _bt(idx: int) -> bool:
            if idx == n_gold:
                return verify_fn(mapping) if verify_fn else True
            for j in cands[idx]:
                if j not in used:
                    mapping[idx] = j
                    used.add(j)
                    if _bt(idx + 1):
                        return True
                    del mapping[idx]
                    used.discard(j)
            return False

        return dict(mapping) if _bt(0) else None

    # ── public API ────────────────────────────────────────────────────────

    def compare(
        self,
        gold_df: Optional[pd.DataFrame],
        gen_df: Optional[pd.DataFrame],
        order_matters: bool = False,
        ignore_extra_columns: bool = True,
        ignore_extra_rows: bool = False,
    ) -> Dict[str, Any]:
        """
        Compare *gold_df* (expected result) with *gen_df* (candidate result).

        Parameters
        ----------
        gold_df : DataFrame or None
            Expected (correct) query result.  ``None`` signals an
            execution error on the gold side.
        gen_df : DataFrame or None
            Candidate query result.  ``None`` signals an execution error.
        order_matters : bool
            Set ``True`` when the query contains ORDER BY (row position
            must match).
        ignore_extra_columns : bool
            When ``True`` (default), *gen_df* may contain additional
            columns beyond those in *gold_df*.
        ignore_extra_rows : bool
            When ``True``, *gen_df* may contain additional rows beyond
            those in *gold_df*.

        Returns
        -------
        dict
            ``{'match': bool, 'details': dict}``
        """
        # ---- None guards (execution error) --------------------------------
        if gold_df is None and gen_df is None:
            return {"match": True, "details": {"reason": "both None"}}
        if gold_df is None or gen_df is None:
            return {
                "match": False,
                "details": {"reason": "one result is None (execution error?)"},
            }

        # ---- empty results ------------------------------------------------
        gold_row_count = len(gold_df)
        gen_row_count = len(gen_df)
        if gold_row_count == 0 and gen_row_count == 0:
            ng = gold_df.shape[1]
            np_ = gen_df.shape[1]
            if ignore_extra_columns and ng > np_:
                return {
                    "match": False,
                    "details": {
                        "reason": (
                            f"gen has fewer columns ({np_}) than gold ({ng})"
                        )
                    },
                }
            if not ignore_extra_columns and ng != np_:
                return {
                    "match": False,
                    "details": {
                        "reason": (
                            f"column count mismatch: gold={ng}, gen={np_}"
                        )
                    },
                }
            return {"match": True, "details": {"reason": "both empty"}}
        if gold_row_count == 0 or gen_row_count == 0:
            return {
                "match": False,
                "details": {
                    "reason": (
                        f"empty mismatch: gold_rows={gold_row_count}, "
                        f"gen_rows={gen_row_count}"
                    )
                },
            }

        # ---- row count ----------------------------------------------------
        n_rows = gold_row_count
        if ignore_extra_rows and n_rows > gen_row_count:
            return {
                "match": False,
                "details": {
                    "reason": (
                        f"gen has fewer rows ({gen_row_count}) than gold ({n_rows})"
                    )
                },
            }
        if not ignore_extra_rows and n_rows != gen_row_count:
            return {
                "match": False,
                "details": {
                    "reason": (
                        f"row count mismatch: gold={n_rows}, "
                        f"gen={gen_row_count}"
                    )
                },
            }

        # ---- column count -------------------------------------------------
        ng = gold_df.shape[1]
        np_ = gen_df.shape[1]
        if ignore_extra_columns and ng > np_:
            return {
                "match": False,
                "details": {
                    "reason": (
                        f"gen has fewer columns ({np_}) than gold ({ng})"
                    )
                },
            }
        if not ignore_extra_columns and ng != np_:
            return {
                "match": False,
                "details": {
                    "reason": (
                        f"column count mismatch: gold={ng}, gen={np_}"
                    )
                },
            }

        # ---- normalise values into plain Python lists ---------------------
        gold_cols = self._normalize_columns(gold_df)
        gen_cols = self._normalize_columns(gen_df)

        # ---- column mapping -----------------------------------------------
        if order_matters:
            cands = self._build_candidates_ordered(
                gold_cols,
                gen_cols,
                n_rows,
                allow_extra_rows=ignore_extra_rows,
            )
            if cands is None:
                return {
                    "match": False,
                    "details": {"reason": "no column candidates (ordered)"},
                }
            mapping = self._find_mapping(cands, ng)
        else:
            cands = self._build_candidates_unordered(
                gold_cols,
                gen_cols,
                allow_extra_rows=ignore_extra_rows,
            )
            if cands is None:
                return {
                    "match": False,
                    "details": {"reason": "no column candidates (unordered)"},
                }

            def _verify(m: Dict[int, int]) -> bool:
                col_order = [m[i] for i in range(ng)]
                gold_rows = [
                    tuple(gold_cols[c][r] for c in range(ng))
                    for r in range(n_rows)
                ]
                gen_rows = [
                    tuple(gen_cols[c][r] for c in col_order)
                    for r in range(gen_row_count)
                ]
                if ignore_extra_rows:
                    return self._multiset_subset(gold_rows, gen_rows)
                return self._multiset_match(gold_rows, gen_rows)

            mapping = self._find_mapping(cands, ng, verify_fn=_verify)

        if mapping is not None:
            if order_matters and ignore_extra_rows:
                col_order = [mapping[i] for i in range(ng)]
                gold_rows = [
                    tuple(gold_cols[c][r] for c in range(ng))
                    for r in range(n_rows)
                ]
                gen_rows = [
                    tuple(gen_cols[c][r] for c in col_order)
                    for r in range(n_rows)
                ]
                if not all(
                    self._tuples_match(gold_row, gen_row)
                    for gold_row, gen_row in zip(gold_rows, gen_rows)
                ):
                    return {
                        "match": False,
                        "details": {
                            "reason": "generated prefix rows do not match gold rows"
                        },
                    }
            return {
                "match": True,
                "details": {
                    "column_mapping": {
                        str(gold_df.columns[g]): str(gen_df.columns[p])
                        for g, p in mapping.items()
                    }
                },
            }

        return {
            "match": False,
            "details": {"reason": "no valid column mapping found"},
        }


# ──────────────────────────────────────────────────────────────────────────────
# Convenience wrappers
# ──────────────────────────────────────────────────────────────────────────────

def execution_accuracy(
    gold_df: Optional[pd.DataFrame],
    gen_df: Optional[pd.DataFrame],
    order_matters: bool = False,
    ignore_extra_columns: bool = True,
    ignore_extra_rows: bool = False,
    rtol: float = 1e-4,
    atol: float = 1e-8,
    case_sensitive: bool = False,
) -> bool:
    """Return **True** when *gen_df* matches *gold_df* under the given settings."""
    calc = ExecutionAccuracyCalculator(
        rtol=rtol, atol=atol, case_sensitive=case_sensitive
    )
    return calc.compare(
        gold_df,
        gen_df,
        order_matters=order_matters,
        ignore_extra_columns=ignore_extra_columns,
        ignore_extra_rows=ignore_extra_rows,
    )["match"]


def semantic_compare(
    gold_df: Optional[pd.DataFrame],
    gen_df: Optional[pd.DataFrame],
    *,
    order_matters: bool = False,
    num_column_matters: bool = True,
    num_row_matters: bool = True,
    strict: bool = False,
    rtol: float = 1e-4,
    atol: float = 1e-8,
    case_sensitive: bool = False,
) -> Dict[str, Any]:
    """
    Compare two result sets using benchmark-provided semantic flags.

    strict=False
        Uses the row metadata directly.

    strict=True
        Ignores the metadata and requires:
          - exact row order
          - exact row count
          - exact column count
    """
    effective_atol = atol if strict else max(atol, RELAXED_ROUNDING_ATOL)
    calc = ExecutionAccuracyCalculator(
        rtol=rtol, atol=effective_atol, case_sensitive=case_sensitive
    )
    return calc.compare(
        gold_df,
        gen_df,
        order_matters=True if strict else order_matters,
        ignore_extra_columns=False if strict else not num_column_matters,
        ignore_extra_rows=False if strict else not num_row_matters,
    )


def semantic_execution_accuracy(
    gold_df: Optional[pd.DataFrame],
    gen_df: Optional[pd.DataFrame],
    *,
    order_matters: bool = False,
    num_column_matters: bool = True,
    num_row_matters: bool = True,
    strict: bool = False,
    rtol: float = 1e-4,
    atol: float = 1e-8,
    case_sensitive: bool = False,
) -> bool:
    """Boolean wrapper around :func:`semantic_compare`."""
    return semantic_compare(
        gold_df,
        gen_df,
        order_matters=order_matters,
        num_column_matters=num_column_matters,
        num_row_matters=num_row_matters,
        strict=strict,
        rtol=rtol,
        atol=atol,
        case_sensitive=case_sensitive,
    )["match"]


def batch_execution_accuracy(
    gold_dfs: List[Optional[pd.DataFrame]],
    gen_dfs: List[Optional[pd.DataFrame]],
    order_matters_list: Optional[List[bool]] = None,
    ignore_extra_rows_list: Optional[List[bool]] = None,
    rtol: float = 1e-4,
    atol: float = 1e-8,
    case_sensitive: bool = False,
    ignore_extra_columns: bool = True,
) -> Dict[str, Any]:
    """
    Evaluate execution accuracy over an entire benchmark.

    Returns
    -------
    dict
        ``{'accuracy': float, 'correct': int, 'total': int,
           'results': [per-query dicts]}``
    """
    assert len(gold_dfs) == len(gen_dfs), (
        "gold and gen lists must have the same length"
    )
    n = len(gold_dfs)
    if order_matters_list is None:
        order_matters_list = [False] * n
    if ignore_extra_rows_list is None:
        ignore_extra_rows_list = [False] * n

    calc = ExecutionAccuracyCalculator(
        rtol=rtol, atol=atol, case_sensitive=case_sensitive
    )
    results: List[Dict] = []
    correct = 0

    for g, p, om, ier in zip(gold_dfs, gen_dfs, order_matters_list, ignore_extra_rows_list):
        try:
            r = calc.compare(
                g,
                p,
                order_matters=om,
                ignore_extra_columns=ignore_extra_columns,
                ignore_extra_rows=ier,
            )
        except Exception as e:
            r = {"match": False, "details": {"error": str(e)}}
        results.append(r)
        correct += int(r["match"])

    return {
        "accuracy": correct / n if n else 0.0,
        "correct": correct,
        "total": n,
        "results": results,
    }


# ──────────────────────────────────────────────────────────────────────────────
# Demo / smoke tests
# ──────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":

    calc = ExecutionAccuracyCalculator()

    # 1) Different column names + different column order
    gold = pd.DataFrame({"name": ["Alice", "Bob"], "age": [30, 25]})
    gen = pd.DataFrame({"user_age": [25, 30], "user_name": ["Bob", "Alice"]})
    r = calc.compare(gold, gen, order_matters=False)
    print(f"Test 1  – diff aliases & col order : {r['match']}  {r['details']}")
    assert r["match"]

    # 2) Order matters → must be row-positional
    gold = pd.DataFrame({"x": [1, 2, 3]})
    gen = pd.DataFrame({"y": [1, 2, 3]})
    r = calc.compare(gold, gen, order_matters=True)
    print(f"Test 2  – order matters (match)    : {r['match']}")
    assert r["match"]

    gen_bad = pd.DataFrame({"y": [3, 2, 1]})
    r = calc.compare(gold, gen_bad, order_matters=True)
    print(f"Test 3  – order matters (mismatch) : {r['match']}")
    assert not r["match"]

    # 3) Float tolerance
    gold = pd.DataFrame({"val": [1.0000001, 2.9999999]})
    gen = pd.DataFrame({"v": [1.0, 3.0]})
    r = calc.compare(gold, gen)
    print(f"Test 4  – float tolerance          : {r['match']}")
    assert r["match"]

    # 4) Type coercion: int vs string
    gold = pd.DataFrame({"id": [1, 2], "score": [99.5, 88.0]})
    gen = pd.DataFrame({"ID": ["1", "2"], "SCORE": ["99.5", "88"]})
    r = calc.compare(gold, gen)
    print(f"Test 5  – type coercion            : {r['match']}")
    assert r["match"]

    # 5) NULL handling  ← previously failing test
    gold = pd.DataFrame({"a": [1, None, 3]})
    gen = pd.DataFrame({"b": [3, np.nan, 1]})
    r = calc.compare(gold, gen, order_matters=False)
    print(f"Test 6  – NULL handling            : {r['match']}")
    assert r["match"]

    # 6) Extra columns (ignored)
    gold = pd.DataFrame({"a": [10]})
    gen = pd.DataFrame({"x": [10], "extra": [999]})
    r = calc.compare(gold, gen, ignore_extra_columns=True)
    print(f"Test 7  – extra columns ignored    : {r['match']}")
    assert r["match"]

    # 7) Extra columns NOT ignored
    r = calc.compare(gold, gen, ignore_extra_columns=False)
    print(f"Test 8  – extra columns strict     : {r['match']}")
    assert not r["match"]

    # 8) Row count mismatch
    gold = pd.DataFrame({"a": [1, 2]})
    gen = pd.DataFrame({"a": [1, 2, 3]})
    r = calc.compare(gold, gen)
    print(f"Test 9  – row count mismatch       : {r['match']}")
    assert not r["match"]

    # 9) Extra rows allowed in relaxed mode
    r = calc.compare(gold, gen, order_matters=True, ignore_extra_rows=True)
    print(f"Test 10 – extra rows relaxed       : {r['match']}")
    assert r["match"]

    # 10) Both empty
    r = calc.compare(pd.DataFrame(), pd.DataFrame())
    print(f"Test 11 – both empty               : {r['match']}")
    assert r["match"]

    # 11) Case insensitive strings
    gold = pd.DataFrame({"city": ["New York", "LONDON"]})
    gen = pd.DataFrame({"c": ["new york", "london"]})
    r = calc.compare(gold, gen)
    print(f"Test 12 – case insensitive         : {r['match']}")
    assert r["match"]

    # 12) Duplicate rows (multiset)
    gold = pd.DataFrame({"v": [1, 1, 2]})
    gen = pd.DataFrame({"v": [1, 2, 2]})
    r = calc.compare(gold, gen, order_matters=False)
    print(f"Test 13 – multiset duplicates      : {r['match']}")
    assert not r["match"]

    # 13) Multiple NULLs (various representations)
    gold = pd.DataFrame({"a": [None, None, 1]})
    gen = pd.DataFrame({"b": [np.nan, 1, np.nan]})
    r = calc.compare(gold, gen, order_matters=False)
    print(f"Test 14 – multiple NULLs mismatch  : {r['match']}")
    assert r["match"]

    # 14) NULLs with order_matters=True
    gold = pd.DataFrame({"a": [None, 1, None]})
    gen = pd.DataFrame({"b": [np.nan, 1, np.nan]})
    r = calc.compare(gold, gen, order_matters=True)
    print(f"Test 15 – NULLs ordered match      : {r['match']}")
    assert r["match"]

    # 15) Semantic strict ignores relaxed flags
    gold = pd.DataFrame({"a": [1, 2]})
    gen = pd.DataFrame({"a": [2, 1]})
    r = semantic_compare(
        gold,
        gen,
        order_matters=False,
        num_column_matters=False,
        num_row_matters=False,
        strict=True,
    )
    print(f"Test 16 – semantic strict          : {r['match']}")
    assert not r["match"]

    # 16) Relaxed semantic compare tolerates 2-decimal rounded aggregates
    gold = pd.DataFrame({"nome_uf": ["Sergipe"], "area_media_ha": [15.4781795718573446]})
    gen = pd.DataFrame(
        {
            "sigla_uf": ["SE"],
            "nome_uf": ["Sergipe"],
            "area_media_hectares": [15.48],
            "quantidade_imoveis": [113280],
        }
    )
    r = semantic_compare(
        gold,
        gen,
        order_matters=False,
        num_column_matters=False,
        num_row_matters=True,
        strict=False,
    )
    print(f"Test 17 – semantic relaxed rounding: {r['match']}")
    assert r["match"]

    # 17) Batch accuracy
    batch = batch_execution_accuracy(
        gold_dfs=[
            pd.DataFrame({"a": [1]}),
            pd.DataFrame({"a": [1, 2]}),
            pd.DataFrame({"a": [1]}),
        ],
        gen_dfs=[
            pd.DataFrame({"b": [1]}),
            pd.DataFrame({"b": [3, 4, 5]}),
            None,
        ],
        ignore_extra_rows_list=[False, True, False],
    )
    print(
        f"\nBatch accuracy: {batch['accuracy']:.2%}  "
        f"({batch['correct']}/{batch['total']})"
    )

    print("\n✅ All tests passed.")
