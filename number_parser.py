#!/usr/bin/env python3
from __future__ import annotations

import argparse
import math
import re
from dataclasses import dataclass
from typing import Optional, Tuple, Iterable, List
import pdfplumber

# REGULAR EXPRESSIONS
""" Certain keywords that indicate that a multiplier should not be applied """
COUNT_CONTEXT_RE = re.compile(r"(strength|workyears|fte|personnel)", re.I)

""" Regex used for finding any kind of raw number.
    Includes negative numbers represented as -number and (number) as well """
NUM_RE = re.compile(r"""
    (?<![\d.])
    \(?-?
    (?:\d{1,3}(?:,\d{3})+|\d+)
    (?:\.\d+)?
    \)?
    (?![\d.])
""", re.VERBOSE)

""" Regex that matches numbers that have some unit/scale indication next to them.
    Does not match when digits are interspersed with letters in a single word. """
LOCAL_SCALED_RE = re.compile(
    r"""
    (?<![A-Za-z0-9])
    (?P<num>
        \(?-?
        (?:\d{1,3}(?:,\d{3})+|\d+)
        (?:\.\d+)?
        \)?
    )
    \s*
    (?P<scale>thousand|thousands|million|millions|billion|billions|trillion|trillions)(?:\b|(?=and)|(?=or)|(?=of))
    """,
    re.IGNORECASE | re.VERBOSE
)

""" Regex that matches numbers that have some unit/scale indiciation next to them,
    but specifically designed to handle PDFs that have abnormally joined words """
LOCAL_SCALED_TIGHT_RE = re.compile(
    r"""
    (?<![A-Za-z0-9])
    (?P<num>
        \(?-?
        (?:\d{1,3}(?:,\d{3})+|\d+)
        (?:\.\d+)?
        \)?
    )
    (?P<scale>thousand|thousands|million|millions|billion|billions|trillion|trillions)
    """,
    re.IGNORECASE | re.VERBOSE
)

""" Regex for matching scale markings like (Dollars in Millions) """
UNIT_MARK_RE = re.compile(
    r"""
    \(
        [^)]*
        (?:
            (?:dollars?|hours?|amounts?|figures?|values?)\s+in\s+
            (?P<word>thousands?|millions?|billions?|trillions?)
            |
            \$\s*(?:in\s*)?(?P<threes>(?<![\d,\.])000(?:s|\'s)?)\b
            |
            \$?\s*'?\s*(?P<threes2>(?<![\d,\.])000(?:s|\'s)?)\b
            |
            (?:
                (?:in\s+\$?\s*)
                |
                (?:\$\s*)
            )
            (?P<abbr>k|m{1,2}|bn|b|tn|t)\b
        )
        [^)]*
    \)
    """,
    re.IGNORECASE | re.VERBOSE
)

""" Regex for matching scale markings but meant to handle pdf parsing abnormalities that may introduce extra spacing 
    for ex. ( H o u r s i n T h o u s a n d s )"""
UNIT_MARK_TIGHT_RE = re.compile(
    r"""
    \(
        [^)]*
        (?:
            (?:dollars?|hours?|amounts?|figures?|values?)in
            (?P<word>thousands?|millions?|billions?|trillions?)
            |
            \$?(?P<threes>(?<![\d,\.])000(?:s|\'s)?)\b
            |
            \$?\s*'?(?P<threes2>(?<![\d,\.])000(?:s|\'s)?)\b
            |
            (?:
                (?:in\$?)|(?:\$)
            )
            (?P<abbr>k|m{1,2}|bn|b|tn|t)\b
        )
        [^)]*
    \)
    """,
    re.IGNORECASE | re.VERBOSE
)

""" Regex that matches for document wide units/scales that may be stated once and should be applied throughout the whole document.
    Not necessarily likely, but a fallback just in case. """
DOC_LEVEL_RE = re.compile(
    r"""
    \b(?:amounts|figures|values|numbers|data)\b
    .*?
    \b(?:in|expressed\s+in|stated\s+in|reported\s+in|shown\s+in)\b
    \s+
    (?P<scale>thousands?|millions?|billions?|trillions?)
    """,
    re.IGNORECASE | re.VERBOSE | re.DOTALL
)

""" Regex for whitespaces """
WS_RE = re.compile(r"\s+")

""" Regex for finding fiscal years, which can be denoted as FY 2024, Fiscal Year 2024, etc. """
FY_CONTEXT_RE = re.compile(r"\bF\s*Y\b|\bFiscal\s+Year\b", re.IGNORECASE)

""" Regex for finding year ranges """
YEAR_RANGE_RE = re.compile(r"\b(19|20)\d{2}\s*[-–]\s*(19|20)\d{2}\b")

""" Regex for finding a standalone year """
BARE_YEAR_RE = re.compile(r"^(19|20)\d{2}$")


# HELPER FUNCTIONS
def normalize_token(s: str):
    """ 
    Removes the curly apostrophe and replaces it with a straight apostrophe
    Makes for better regex comparisons 
    """
    return s.replace("’", "'").strip()

def clean_number_str(s: str):
    """ Removes any commas and currency symbols from a string representing number """
    s = s.replace(",", "")
    s = s.replace("$", "").replace("€", "").replace("£", "")
    return s.strip()

def safe_float(s: str):
    """ Takes in a string and returns a valid float if possible """
    try:
        v = float(s)
        return v if math.isfinite(v) else None
    except Exception:
        return None

def convert_number(tok: str):
    """ 
    Converts numbers from strings into floats 
    Handles conversion of negative numbers represented with () or with - 
    """
    t = tok.strip()
    t = t.rstrip("),;:.")
    negative = False

    if t.startswith("(") and t.endswith(")"):
        negative = True
        t = t[1:-1].strip()
    if t.startswith("-"):
        negative = True
        t = t[1:].strip()

    t = clean_number_str(t)

    if not re.fullmatch(r"\d+(\.\d+)?", t):
        return None
    v = safe_float(t)
    if v is None:
        return None
    return -v if negative else v

def word_to_multiplier(token: str):
    """ Takes in a string that represents a multiplier and returns the float equivalent """
    t = token.lower().strip()
    conversion = {
        "k": 1e3, "thousand": 1e3, "thousands": 1e3, "000": 1e3, "000s": 1e3, "000's": 1e3,
        "m": 1e6, "mm": 1e6, "million": 1e6, "millions": 1e6,
        "b": 1e9, "bn": 1e9, "billion": 1e9, "billions": 1e9,
        "t": 1e12, "tn": 1e12, "trillion": 1e12, "trillions": 1e12,
    }
    return conversion.get(t)

def is_year_token(tok: str):
    """ Checks if a string represents a year in the 1900s or the 2000s """
    s = tok.strip().replace(",", "").strip("()")
    return bool(re.fullmatch(r"(19|20)\d{2}", s))

def is_year_like_token_in_context(tok: str, text: str) -> bool:
    """
    Returns True if looks like a bare 4-digit year and the surrounding text indicates a year/FY context. 
    This avoids letting years win the adjusted largest-number search (because years should not be scaled)
    while still allowing 4-digit non-year values elsewhere.
    """
    t = tok.strip().replace(",", "").strip("()")
    if not BARE_YEAR_RE.fullmatch(t):
        return False
    return bool(FY_CONTEXT_RE.search(text) or YEAR_RANGE_RE.search(text))

def is_percent_context(text: str):
    """ Check if a number is a percentage """
    return "%" in text

def is_narrative_cell(text: str):
    """ 
    Checks if a segment of text is composed mostly of letters rather than with words,
    indicating that it is unlikely to be a numeric table 
    """
    if not text:
        return False
    letters = sum(ch.isalpha() for ch in text)
    digits = sum(ch.isdigit() for ch in text)
    return letters >= 40 and letters > 5 * max(digits, 1)

def has_dollar_near(text: str, token: str):
    """ 
    Checks if a $ is within 10 characters of the beginning provided string. 
    Essentially trying to check if the provided string is a monetary value or not.
    A limit of 10 characters has been set to account for pdf parsing abnormalities that may introduce extra spaces. 
    """
    try:
        i = text.index(token)
    except ValueError:
        return False
    prefix = text[max(0, i-10):i]
    return "$" in prefix

def tight_text(s: str):
    """ 
    Removes whitespaces between letters of words.
    Necessary because some pdfs render slightly off.
    """
    return WS_RE.sub("", s or "")

def iter_numbers_in_text_variants(text: str):
    """
    Yield number-like tokens from text.

    Strategy:
      1) Scan raw text first.
      2) Also scan a whitespace-stripped variant when the text looks "spaced-out"
         (common in PDFs where each character is a separate word), because raw scanning
         will otherwise only see single digits.
      3) Avoid scanning the tight variant for normal table text to prevent gluing
         adjacent columns together; we mitigate gluing by inserting '|' separators
         in extract_page_lines().
    """
    if not text:
        return

    seen = set()
    raw_tokens = []

    for m in NUM_RE.finditer(text):
        tok = m.group(0)
        if tok not in seen:
            seen.add(tok)
            raw_tokens.append(tok)
            yield tok

    # If the line appears as though it has spaced-out characters, raw_tokens will probably just be single digits.
    # In this case, scan the tight variant as well.
    looks_spaced = (
        (len(re.findall(r"\b\d\b", text)) >= 8 and len(re.findall(r"\b\d{2,}\b", text)) == 0)
        or bool(re.search(r"\d\s*[,\.]\s*\d", text))
        or (len(re.findall(r"\b[A-Za-z]\b", text)) >= 12 and len(text) >= 40)
    )
    max_digits = 0
    for t in raw_tokens:
        td = re.sub(r"[^0-9]", "", t)
        max_digits = max(max_digits, len(td))

    if not looks_spaced:
        return

    # If we already saw multi-digit numbers in raw text, tight scan usually isn't needed.
    if max_digits >= 3:
        return

    tight = tight_text(text)
    if tight == text:
        return

    for m in NUM_RE.finditer(tight):
        tok = m.group(0)
        if tok not in seen:
            seen.add(tok)
            yield tok


def detect_doc_level_multiplier(text: str):
    """
    Searches for any indicators of units/scales that are meant to span the entire pdf document.
    For ex. something like "All tables in millions"
    Backup option just in case.
    """
    text = normalize_token(text)
    best_mult = 1.0

    for m in UNIT_MARK_RE.finditer(text):
        mult = unit_match_to_multiplier(m)
        if mult > best_mult:
            best_mult = float(mult)

    md = DOC_LEVEL_RE.search(text)
    if md:
        tok = md.group("scale").lower().rstrip("s")
        mult = word_to_multiplier(tok)
        if mult and mult > best_mult:
            best_mult = float(mult)

    return best_mult

def local_scaled_value(text: str):
    """
    Return the largest locally-scaled value found in text, e.g. "346 million" -> 346e6.

    Handles both normal text (with word boundaries) and tight-text produced from
    abnormally spaced-out PDFs where "million" may be directly followed by letters.
    """
    best = None
    if not text:
        return None

    # 1) Normal text (safer)
    for m in LOCAL_SCALED_RE.finditer(text):
        num = convert_number(m.group("num"))
        if num is None:
            continue
        mult = word_to_multiplier(m.group("scale").lower().rstrip("s"))
        if not mult:
            continue
        v = num * mult
        if best is None or v > best:
            best = v

    # 2) Tight text (recover joined tokens like "346millioncashflow")
    tight = tight_text(text)
    for m in LOCAL_SCALED_TIGHT_RE.finditer(tight):
        num = convert_number(m.group("num"))
        if num is None:
            continue
        mult = word_to_multiplier(m.group("scale").lower().rstrip("s"))
        if not mult:
            continue
        v = num * mult
        if best is None or v > best:
            best = v

    return best


def unit_match_to_multiplier(m: re.Match):
    """ 
    Takes in a regex match and returns its corresponding numerical multiplier.
    If no multiplier/scale is identified, returns 1. 
    """
    tok = None
    if m.group("word"):
        tok = m.group("word").lower()
        tok = tok.rstrip("s") # if you had something like 'millions', this changes it to 'million'
        mult = word_to_multiplier(tok)
        return int(mult) if mult else 1

    if m.group("threes") or m.group("threes2"):
        return 1000

    if m.group("abbr"):
        tok = m.group("abbr").lower()
        mult = word_to_multiplier(tok)
        return int(mult) if mult else 1

    return 1

# FUNCTIONS FOR IDENTIFYING AND MATCHING SCALES
def group_page_words(page, y_tol: float = 3.0):
    """
    Groups together the words on a page by line positioning information
    Returns a list of words with their top and bottom positions
    """
    words = page.extract_words(extra_attrs=["x0", "x1", "top", "bottom"]) or []
    words = sorted(words, key=lambda w: (w["top"], w["x0"]))

    lines = []
    for w in words:
        if not lines or abs(w["top"] - lines[-1]["top"]) > y_tol:
            lines.append({"top": float(w["top"]), "bottom": float(w["bottom"]), "words": [w]})
        else:
            lines[-1]["bottom"] = max(lines[-1]["bottom"], float(w["bottom"]))
            lines[-1]["words"].append(w)
    return lines

def find_unit_marker_lines(page, y_tol: float = 3.0):
    """
    Identifies unit/scale markers and returns a list of the markers as text, the actual multipliers, and their positions on the page.
    Returns List[{"text": str, "mult": float, "top": float, "bottom": float, "line_text": str}].
    """
    lines = group_page_words(page, y_tol)

    # searches each line for markers
    markers: List[dict] = []
    for line in lines:
        txt = " ".join(w["text"] for w in line["words"])
        m = UNIT_MARK_RE.search(txt)
        tight = tight_text(txt)
        if not m:
            m = UNIT_MARK_TIGHT_RE.search(tight)
        if not m:
            continue

        mult = unit_match_to_multiplier(m)
        if mult == 1:
            continue
        markers.append({
            "text": m.group(0),
            "mult": float(mult),
            "top": float(line["top"]),
            "bottom": float(line["bottom"]),
            "line_text": txt,
        })

    markers.sort(key=lambda d: d["top"])
    return markers

def extract_page_lines(page, y_tol: float = 3.0, gap_tol: float = 12.0):
    """
    Return page text lines with approximate vertical positions (top).

    We also insert a non-whitespace column separator '|' when there is a large horizontal
    gap between consecutive words on the same line. This is critical for PDFs that
    render tables as spaced-out single characters: collapsing whitespace (tight_text)
    would otherwise glue adjacent columns into a fake number.
    """
    lines = group_page_words(page, y_tol)
    out: List[dict] = []
    for ln in lines:
        words = [w for w in ln["words"] if w.get("text")]
        if not words:
            continue
        parts = []
        prev = None
        for w in words:
            txt = normalize_token(w["text"])
            if not txt:
                continue
            if prev is not None:
                try:
                    gap = float(w["x0"]) - float(prev["x1"])
                except Exception:
                    gap = 0.0
                if gap > gap_tol:
                    parts.append("|")  # column separator sentinel (NOT removed by tight_text)
            parts.append(txt)
            prev = w
        line_txt = " ".join(parts).strip()
        if line_txt:
            out.append({"text": line_txt, "top": ln["top"], "bottom": ln["bottom"]})
    return out


def get_page_default_unit(page):
    """
    Searches for a unit/scale marking in the top 15% (aka the header) of the page that would apply to everything on the page.
    This unit/scale applies to everything below marker_bottom_y on the page unless overridden.
    Returns (mult, marker_bottom_y)
    """
    markers = find_unit_marker_lines(page)
    if not markers:
        return 1.0, 0.0

    page_h = float(page.height)
    # Choose the first marker in top 15% of page
    for mk in markers:
        if mk['top'] <= 0.15 * page_h and str(mk.get('line_text','')).lstrip().startswith('('):
            return float(mk["mult"]), float(mk["bottom"])

    return 1.0, 0.0


def attach_markers_to_tables(page):
    """
    Matches up unit/scale markings to the nearest table, which can either be the table that contains it or the table beneath it
    Return a list of scopes:
      { table_bbox, mult, apply_below_y, reason }
    """
    tables = page.find_tables() or []
    table_bboxes = [t.bbox for t in tables]  # (x0, top, x1, bottom)
    markers = find_unit_marker_lines(page)

    scopes: List[dict] = []
    for mk in markers:
        m_bottom = mk["bottom"]

        best_idx = None
        best_dist = None

        for i, (_x0, t_top, _x1, t_bottom) in enumerate(table_bboxes):
            t_top = float(t_top)
            t_bottom = float(t_bottom)

            # Marker is inside the table bbox => belongs to that table
            if t_top <= m_bottom <= t_bottom:
                best_idx = i
                best_dist = -1.0
                break

            # Marker above a table => candidate
            if m_bottom < t_top:
                dist = t_top - m_bottom
                if best_dist is None or dist < best_dist:
                    best_dist = dist
                    best_idx = i

        if best_idx is None:
            continue

        tb = table_bboxes[best_idx]
        tb_top = float(tb[1])

        # If the unit/scale marking is inside of a table box, it typically describes the table itself.
        # The code below scales the entire table content, including numbers on the same line as the marking, so we start at the top of the table.
        # If the unit/scale marking is above the table, we will only scale any content that is below the marker.
        inside_table = False
        _x0, t_top, _x1, t_bottom = tb
        if float(t_top) <= float(m_bottom) <= float(t_bottom):
            inside_table = True

        apply_below = tb_top if inside_table else max(tb_top, float(m_bottom))

        scopes.append({
            "table_bbox": tb,
            "mult": float(mk["mult"]),
            "apply_below_y": apply_below,
            "reason": f"{mk['text']} -> table[{best_idx}]",
        })

    return scopes

def multiplier_for_table_bbox(table_bbox, scopes: List[dict]):
    """
    Picks the unit/scale scope to apply to a table by checking whether the table's bbox center point lies within a scope bbox
    """
    x0, top, x1, bottom = table_bbox
    cx = (float(x0) + float(x1)) / 2.0
    cy = (float(top) + float(bottom)) / 2.0

    for sc in scopes:
        sx0, stop, sx1, sbot = sc["table_bbox"]
        if sx0 <= cx <= sx1 and stop <= cy <= sbot:
            return float(sc["mult"]), f"{sc['reason']} (apply y >= {sc['apply_below_y']:.1f})"

    return 1.0, "no scoped unit"

# Custom dataclass that stores a value and its page
@dataclass
class Best:
    value: float
    page: int

def update_best(best: Optional[Best], val: float, page: int):
    """
    Helper function for updating Best object.
    Only updates Best object if the provided value is greater than what is stored in the object
    """
    if best is None or val > best.value:
        return Best(val, page)
    return best

# MAIN PARSING LOGIC HERE
def extract_max_numbers(pdf_path: str):
    """
    This function is the top-level function that handles all of the overall logic of parsing through pdf pages for the largest raw and adjusted numbers.
    Returns two Best objects: the largest raw number and the largest adjusted number.
    """
    best_raw: Optional[Best] = None
    best_adj: Optional[Best] = None

    with pdfplumber.open(pdf_path) as pdf:
        full_text = "\n".join((p.extract_text() or "") for p in pdf.pages)
        doc_mult = detect_doc_level_multiplier(full_text)

        for pi, page in enumerate(pdf.pages, start=1):
            page_text = page.extract_text() or ""

            page_default_mult, page_default_y = get_page_default_unit(page)

            # Scoped table units for current page
            scopes = attach_markers_to_tables(page)

            # --- for all TABLES found on page with find_tables ---
            table_objs = page.find_tables() or []
            table_bboxes = [t.bbox for t in table_objs]
            for t_idx, t in enumerate(table_objs):
                table_bbox = t.bbox
                table = t.extract()  # list[list[str|None]]

                table_mult, table_reason = multiplier_for_table_bbox(table_bbox, scopes)

                if table_mult == 1.0 and page_default_mult != 1.0:
                    # Apply page default if the table is below the header marker and there's no specific table header
                    _x0, t_top, _x1, _t_bottom = table_bbox
                    if float(t_top) >= page_default_y:
                        table_mult = page_default_mult

                # If the unit/scale marker is inside of the extracted table,
                # only apply the scaling to rows that are BELOW the marking.
                header_rows_to_skip = 1
                marker_row_idx = None
                if table_mult != 1.0:
                    for rr, row in enumerate(table):
                        joined = " ".join(normalize_token(str(x)) for x in row if x)
                        joined_tight = tight_text(joined)

                        mm = UNIT_MARK_RE.search(joined) or UNIT_MARK_TIGHT_RE.search(joined_tight)
                        if not mm:
                            continue

                        # Guard against narrative parentheses like "(costing between $250,000 and $6,000,000)"
                        looks_like_unit = (
                            re.search(r"\b(dollars?|hours?|amounts?|figures?|values?)\b", joined, re.I)
                            and (
                                re.search(r"\b(thousands?|millions?|billions?|trillions?)\b", joined, re.I)
                                or re.search(r"\b000\b", joined_tight)
                            )
                        )
                        if not looks_like_unit:
                            continue

                        marker_row_idx = rr
                        break

                    if marker_row_idx is not None:
                        # If the row containing the unit/scale marking also has numeric values,
                        # then the values in that row should be scaled as well.
                        row_texts = [normalize_token(str(x)) for x in table[marker_row_idx] if x]
                        row_joined = " ".join(row_texts)
                        has_nums = any(convert_number(tok) is not None for tok in iter_numbers_in_text_variants(row_joined))
                        header_rows_to_skip = marker_row_idx if has_nums else (marker_row_idx + 1)

                for r, row in enumerate(table):
                    for c, cell in enumerate(row):
                        if not cell or not str(cell).strip():
                            continue
                        cell_text = normalize_token(str(cell))

                        # RAW numbers
                        for tok in iter_numbers_in_text_variants(cell_text):
                            raw = convert_number(tok)
                            if raw is None:
                                continue
                            best_raw = update_best(best_raw, raw, pi)

                            # ADJUSTED number
                            # 1) local scale is given priority
                            local_best = local_scaled_value(cell_text)
                            if local_best is not None:
                                best_adj = update_best(best_adj, local_best, pi)
                                continue

                            # 2) table scoped unit (only applies under marker => approximate with row skip)
                            mult = 1.0
                            reason = "no scale"

                            if table_mult != 1.0 and (marker_row_idx is None or r >= header_rows_to_skip):
                                mult = table_mult
                                reason = table_reason

                                # Do not scale narrative currency paragraphs accidentally captured as table cells.
                                if is_narrative_cell(cell_text) and "$" in cell_text:
                                    mult = 1.0
                                    reason = "no scale (narrative $ text)"

                            adj = raw
                            if mult != 1.0 and (not is_year_token(tok)) and (not is_percent_context(cell_text)) and (not COUNT_CONTEXT_RE.search(cell_text)):
                                adj = raw * mult

                            if not is_year_like_token_in_context(tok, cell_text):
                                best_adj = update_best(
                                    best_adj,
                                    adj,
                                    pi
                                )

            # --- for NON-TABLE text (page narrative) ---        

            # If we have a page-level header unit in the top 15% of the page and no detected tables, it is safe and
            # more accurate to parse the plain text rendering (page.extract_text()) and apply that unit
            # globally (subject to the usual year/%/count/$ guards).
            header_unit_global = (page_default_mult != 1.0) and (page_default_y <= 0.15 * float(page.height)) and (not table_bboxes)

            if header_unit_global:
                for line in (page.extract_text() or "").splitlines():
                    line = normalize_token(line)
                    if not line:
                        continue

                    # Local scaling is given priority
                    lsv = local_scaled_value(line)
                    if lsv is not None:
                        best_adj = update_best(best_adj, lsv, pi)

                    for tok in iter_numbers_in_text_variants(line):
                        raw = convert_number(tok)
                        if raw is None:
                            continue
                        best_raw = update_best(best_raw, raw, pi)

                        mult = 1.0
                        # Do not scale explicit currency amounts like '$6,000,000' in narrative text
                        if "$" not in line:
                            mult = page_default_mult

                        adj = raw
                        if mult != 1.0 and (not is_year_token(tok)) and (not is_percent_context(line)) and (not COUNT_CONTEXT_RE.search(line)):
                            adj = raw * mult

                        if not is_year_like_token_in_context(tok, line):

                            best_adj = update_best(best_adj, adj, pi)

            else:
                # Default path: use word-based line extraction so we can respect the page header unit boundary.
                for li in extract_page_lines(page):
                    # Skip text lines that fall inside detected tables
                    y = float(li.get('top', 0.0))
                    if any(float(b[1]) - 1.0 <= y <= float(b[3]) + 1.0 for b in table_bboxes):
                        continue
                    line = normalize_token(li['text'])
                    if not line:
                        continue

                    # local scales like '12 million' are given priority over any other unit/scale marking
                    lsv = local_scaled_value(line)
                    if lsv is not None:
                        best_adj = update_best(best_adj, lsv, pi)

                    for tok in iter_numbers_in_text_variants(line):
                        raw = convert_number(tok)
                        if raw is None:
                            continue
                        best_raw = update_best(best_raw, raw, pi)

                        mult = 1.0
                        # Apply page default unit to everything below the header marker
                        if page_default_mult != 1.0 and float(li['top']) >= float(page_default_y):
                            if "$" not in line:
                                mult = page_default_mult

                        adj = raw
                        # Ensures that the page default unit is not being applied to a year, percent, or any numbers that are provided in a counting context
                        if mult != 1.0 and (not is_year_token(tok)) and (not is_percent_context(line)) and (not COUNT_CONTEXT_RE.search(line)):
                            adj = raw * mult

                        if not is_year_like_token_in_context(tok, line):

                            best_adj = update_best(best_adj, adj, pi)

    return best_raw, best_adj


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf_path")
    args = ap.parse_args()

    best_raw, best_adj = extract_max_numbers(args.pdf_path)

    if best_raw is None:
        print("No numbers found.")
        return 2

    print("\n=== Largest Raw Number ===")
    print(f"Value: {best_raw.value:g}")
    print(f"Page: {best_raw.page}")

    if best_adj is None:
        best_adj = best_raw

    print("\n=== Largest Adjusted Number ===")
    print(f"Value: {best_adj.value:g}")
    print(f"Page: {best_adj.page}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())