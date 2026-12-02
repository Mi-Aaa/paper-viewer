"""Replace horizontal prose inside the text areas of a copy of a PDF page."""
import re
from functools import lru_cache

import pymupdf as pdf

LATIN_WORD = re.compile(r"[A-Za-z]{3}")
MATH_FONT = re.compile(r"(?:CMMI|CMSY|CMEX|Math|MSAM|MSBM)", re.I)
FORMULA_FONT = re.compile(r"(?:CM(?:R|BX|MI|SY|EX|SS|TI|TT)\d|Math|MSAM|MSBM)", re.I)
TOKEN = re.compile(r"[!-~]+|[^\S\n]+|[^\x00-\x7f]|\n")
TEXT_GAP = 0.35
NO_LINE_START = "、。，．・：；？！)]｝〕〉》」』】）"


@lru_cache(maxsize=1)
def japanese_font():
    return pdf.Font("cjk")


def needs_translation_retry(source, target):
    return not target or (
        len(re.findall(r"(?<![\w-])[A-Za-z]{2,}(?![\w-])", source)) >= 2
        and not re.search(r"[ぁ-んァ-ヶ一-龯]", target)
    )


def line_text(line):
    return "".join(span["text"] for span in line["spans"]).strip()


def math_line(line):
    text = line_text(line)
    return (len(LATIN_WORD.findall(text)) <= 2
            and (any(MATH_FONT.search(span["font"]) for span in line["spans"])
                 or re.search(r"[=∑∫√≤≥≈×]", text)))


def region_lines(block, protected):
    """Keep lines in separate regions when the extractor merges columns or equations."""
    lines = [line for line in block["lines"] if line_text(line)]
    if not lines:
        return []
    groups = []
    for line in lines:
        box = pdf.Rect(line["bbox"])
        if id(line) in protected or math_line(line) or tuple(line["dir"]) != (1.0, 0.0):
            groups.append([line])
            continue
        for group in reversed(groups):
            prior = group[-1]
            if id(prior) in protected or math_line(prior) or tuple(prior["dir"]) != (1.0, 0.0):
                continue
            previous = pdf.Rect(prior["bbox"])
            overlap = min(box.x1, previous.x1) - max(box.x0, previous.x0)
            if (box.y0 - previous.y0 > .65 * min(box.height, previous.height)
                    and box.y0 - previous.y1 < max(box.height, previous.height)
                    and overlap > .55 * min(box.width, previous.width)):
                group.append(line)
                break
        else:
            groups.append([line])
    return groups


def split_lines(text, font, size, width):
    lines = []
    line = ""
    for token in TOKEN.findall(text):
        if token == "\n":
            lines.append(line.rstrip())
            line = ""
            continue
        if font.text_length(token, size) > width:
            return []
        candidate = line + token
        if line and font.text_length(candidate.rstrip(), size) > width:
            if token in NO_LINE_START and len(line) > 1:
                lines.append(line[:-1].rstrip())
                line = line[-1] + token
            else:
                lines.append(line.rstrip())
                line = token.lstrip()
        else:
            line = candidate.lstrip()
    if line.strip():
        lines.append(line.rstrip())
    return lines


def fit_text(text, box, font, original_size, centered, obstacles, *, minimum_scale=.5):
    # Reserve the full font height for every line, plus clearance between ink boxes.
    font_height = font.ascender - font.descender
    for step in range(20, 9, -1):
        size = original_size * step / 20
        if size < max(min(5.0, original_size), original_size * minimum_scale):
            break
        rows = split_lines(text, font, size, box.width - 2 * TEXT_GAP)
        if not rows:
            continue
        leading = size * font_height + TEXT_GAP
        height = leading * (len(rows) - 1) + size * font_height
        clearance = box.height - height - 2 * TEXT_GAP
        if clearance < 0:
            continue
        for alignment in (.5, 1.0, 0.0):
            placed = []
            for index, row in enumerate(rows):
                width = font.text_length(row, size)
                x = box.x0 + ((box.width - width) / 2 if centered else TEXT_GAP)
                top = box.y0 + TEXT_GAP + clearance * alignment + index * leading
                ink = pdf.Rect(x, top, x + width, top + size * font_height)
                if (ink.x1 > box.x1 - TEXT_GAP
                        or any(ink.intersects(other) for other in obstacles)):
                    break
                placed.append((x, top + size * font.ascender, row, ink))
            if len(placed) == len(rows):
                return size, placed
    return None


def character_boxes(line):
    return [pdf.Rect(char["bbox"]) for span in line["spans"] for char in span["chars"]
            if not char["c"].isspace() and not pdf.Rect(char["bbox"]).is_empty]


def redaction_strips(spans, neighbors):
    strips = []
    for span in spans:
        x0, _, x1, _ = span["bbox"]
        baseline = span["origin"][1]
        size = span["size"]
        strip = pdf.Rect(x0, baseline - size * .42, x1, baseline - size * .16)
        strips.append(strip)
        # Superscripts and unusual font metrics can leave source glyphs outside
        # the baseline strip. Give each missed glyph a removal point of its own.
        for char in span["chars"]:
            glyph = pdf.Rect(char["bbox"])
            if char["c"].isspace() or glyph.is_empty or strip.intersects(glyph):
                continue
            center = (glyph.tl + glyph.br) / 2
            strips.append(pdf.Rect(center.x - .05, center.y - .05, center.x + .05, center.y + .05))
    if any(strip.intersects(neighbor) for strip in strips for neighbor in neighbors):
        return []
    return strips


def fractional_box(box, page):
    visible = box * page.rotation_matrix & page.rect
    frame = page.rect
    return [round(value, 6) for value in (
        (visible.x0 - frame.x0) / frame.width, (visible.y0 - frame.y0) / frame.height,
        visible.width / frame.width, visible.height / frame.height,
    )]


def extract_layout(page):
    blocks = page.get_text("rawdict", flags=pdf.TEXTFLAGS_DICT & ~pdf.TEXT_PRESERVE_IMAGES)["blocks"]
    all_lines = []
    for block in blocks:
        for line in block["lines"]:
            for span in line["spans"]:
                span["text"] = "".join(char["c"] for char in span["chars"])
            all_lines.append((id(line), pdf.Rect(line["bbox"]), character_boxes(line)))
    graphics = [
        box + (-8, -8, 8, 8) for box in page.cluster_drawings(x_tolerance=12, y_tolerance=9)
        if box.width > 25 and box.height > 6
    ]
    graphics.extend(pdf.Rect(image["bbox"]) for image in page.get_image_info())
    protected = {identity for identity, rect, _ in all_lines if any(rect.intersects(area) for area in graphics)}
    groups = [lines for block in sorted(blocks, key=lambda item: (item["bbox"][3], item["bbox"][0]))
              for lines in region_lines(block, protected)]
    return all_lines, graphics, protected, groups


def region_key(lines):
    return tuple(lines[0]["bbox"]), "\n".join(map(line_text, lines))


def boundary_regions(page, layout):
    """Select body candidates in reading order, excluding headers, footers and graphics."""
    if page.rotation:
        return None, None
    _, _, protected, groups = layout
    candidates = []
    for lines in groups:
        first, last = lines[0], lines[-1]
        box, source = region_key(lines)
        size = max(span["size"] for span in first["spans"])
        if (id(first) in protected or tuple(first["dir"]) != (1.0, 0.0)
                or math_line(first) or size < 7 or len(LATIN_WORD.findall(source)) < 3
                or re.match(r"^(?:Figure|Table|Algorithm)\s+\d", source)):
            continue
        if box[1] < page.rect.height * .045 or last["bbox"][3] > page.rect.height * .96:
            continue
        candidates.append((lines, size))
    if not candidates:
        return None, None
    head = min(candidates, key=lambda item: item[0][0]["bbox"][1])
    tail = max(candidates, key=lambda item: item[0][-1]["bbox"][3])
    left = [item for item in candidates if item[0][0]["bbox"][2] < page.rect.width * .55]
    right = [item for item in candidates if item[0][0]["bbox"][0] > page.rect.width * .48]
    if left and right:
        head = min(left, key=lambda item: item[0][0]["bbox"][1])
        tail = max(right, key=lambda item: item[0][-1]["bbox"][3])
    return (head if head[0][0]["bbox"][1] < page.rect.height * .24 else None,
            tail if tail[0][-1]["bbox"][3] > page.rect.height * .76 else None)


def compose_page(page, resolve, source_units, *, layout=None, continuations=None):
    entries, regions = [], []
    writers = {}
    skipped = 0
    warnings = []
    all_lines, graphic_areas, protected, groups = layout or extract_layout(page)
    if not groups and any(area.get_area() > page.rect.get_area() * .4 for area in graphic_areas):
        skipped = 1
        warnings.append({"source": "", "reason": "no_extractable_text", "box": [0, 0, 1, 1]})
    placed_ink = []
    right_edge = max((rect.x1 for _, rect, _ in all_lines), default=page.rect.width - 36)
    pending = [(lines, False) for lines in groups]
    continuations = continuations or {}
    while pending:
        lines, fallback = pending.pop(0)
        key = region_key(lines)
        raw = key[1]
        prose = (bool(LATIN_WORD.search(raw)) and not math_line(lines[0])
                 and not lines[0].get("verbatim", False))
        start = len(entries)
        replacement = continuations.get(key)
        requests = list(source_units(raw)) if prose else [(raw, True)]
        if replacement and prose:
            requests = replacement
        output = [resolve(text, verbatim) if isinstance(verbatim, bool) else {"en": text, "ja": verbatim}
                  for text, verbatim in requests]
        entries.extend(output)
        box = pdf.Rect()
        for line in lines:
            box |= pdf.Rect(line["bbox"])
        if box.is_empty:
            continue
        regions.append({"box": fractional_box(box, page), "start": start, "count": len(output)})
        if not prose:
            continue
        missing = [item["en"] for item, (_, verbatim) in zip(output, requests)
                   if verbatim is False and needs_translation_retry(item["en"], item["ja"])]
        if all(item["en"] == item["ja"] for item in output):
            if missing:
                skipped += 1
                regions[-1]["status"] = "untranslated"
                warnings.append({"source": " ".join(missing), "reason": "translation_echo", "box": regions[-1]["box"]})
            continue
        if id(lines[0]) in protected or tuple(lines[0]["dir"]) != (1.0, 0.0):
            skipped += 1
            regions[-1]["status"] = "untranslated"
            warnings.append({"source": raw, "reason": "protected_graphic_or_rotation", "box": regions[-1]["box"]})
            continue
        spans = [span for line in lines for span in line["spans"] if span["text"].strip()]
        dominant = max(spans, key=lambda span: len(span["text"]))
        font = japanese_font()
        # Nearby source sizes share a target size within the same typographic role.
        preferred_size = round(dominant["size"] * 2) / 2
        target = " ".join(item["ja"] for item in output)
        # Preserve repeated centered lines such as titles within their original area.
        centered = (len(lines) > 1
                    and max(line["bbox"][0] for line in lines) - box.x0 > 4
                    and max(abs((line["bbox"][0] + line["bbox"][2]) / 2
                                - (box.x0 + box.x1) / 2) for line in lines) < 3)
        own_lines = {id(line) for line in lines}
        own_chars = {tuple(char) for line in lines for char in character_boxes(line)} if fallback else set()
        neighbors = [char for identity, rect, chars in all_lines
                     if identity not in own_lines and rect.y0 < box.y1 + 4 and rect.y1 > box.y0 - 4
                     for char in chars if tuple(char) not in own_chars]
        strips = redaction_strips(spans, neighbors)
        obstacles = [rect + (-TEXT_GAP, -TEXT_GAP, TEXT_GAP, TEXT_GAP)
                     for rect in [*neighbors, *placed_ink] if rect.intersects(box)]
        obstacles.extend(area for area in graphic_areas if area.intersects(box))
        fit = fit_text(target, box, font, preferred_size, centered, obstacles, minimum_scale=.9) if strips else None
        # A heading or a prose fragment may use the empty space to its right.
        # Bound expansion by every original glyph, graphic and placed translation.
        if not fit and strips:
            expanded = pdf.Rect(box)
            limit = right_edge
            for obstacle in [*neighbors, *placed_ink, *graphic_areas]:
                if obstacle.y0 < box.y1 and obstacle.y1 > box.y0 and obstacle.x0 >= box.x1 - .01:
                    limit = min(limit, obstacle.x0 - 2 * TEXT_GAP)
            expanded.x1 = max(box.x1, limit)
            expansion_obstacles = [rect + (-TEXT_GAP, -TEXT_GAP, TEXT_GAP, TEXT_GAP)
                                   for rect in [*neighbors, *placed_ink, *graphic_areas]]
            if expanded.x1 > box.x1 + 2 and not centered:
                fit = fit_text(target, expanded, font, preferred_size, False, expansion_obstacles,
                               minimum_scale=.9)
            if not fit:
                fit = fit_text(target, box, font, preferred_size, centered, obstacles)
            if not fit and expanded.x1 > box.x1 + 2:
                fit = fit_text(target, expanded, font, preferred_size, centered, expansion_obstacles)
            if not fit:
                # Recover a clipped descender or one extra row using adjacent whitespace.
                frame = page.rect * page.derotation_matrix
                expanded.y0 = max(frame.y0, box.y0 - 3)
                expanded.y1 = min(frame.y1, box.y1 + 3)
                fit = fit_text(target, expanded, font, preferred_size, centered, expansion_obstacles)
        if not fit:
            if not fallback and not replacement:
                # Retry prose separately around the original mathematical spans.
                # Do not discard a whole paragraph merely because an equation
                # or a superscript shares its extraction bounding box.
                fragments = []
                for line in lines:
                    chunk = []
                    def flush():
                        if chunk:
                            rect = pdf.Rect()
                            for span in chunk:
                                rect |= pdf.Rect(span["bbox"])
                            fragment = {**line, "spans": list(chunk), "bbox": tuple(rect)}
                            # 'for i = ...' is a mathematical qualifier, not an
                            # independent English sentence ('～のために').
                            qualifier = line_text(fragment) in {"for", "to"} and any(
                                FORMULA_FONT.search(span["font"]) for span in line["spans"])
                            fragments.append((fragment, qualifier))
                            chunk.clear()
                    for span in line["spans"]:
                        if FORMULA_FONT.search(span["font"]) or span["size"] < dominant["size"] * .8:
                            flush()
                            fragments.append(({**line, "spans": [span], "bbox": span["bbox"]}, True))
                        else:
                            chunk.append(span)
                    flush()
                candidates = [(fragment, formula) for fragment, formula in fragments
                              if line_text(fragment)]
                if len(candidates) > 1 and any(formula for _, formula in candidates):
                    del entries[start:]
                    regions.pop()
                    # Formula fragments remain in the PDF and in alignment data.
                    for fragment, formula in reversed(candidates):
                        if formula:
                            fragment = {**fragment, "verbatim": True}
                        pending.insert(0, ([fragment], True))
                    continue
            skipped += 1
            regions[-1]["status"] = "untranslated"
            warnings.append({"source": raw, "reason": "insufficient_safe_space", "box": regions[-1]["box"]})
            continue
        if missing:
            skipped += 1
            warnings.append({"source": " ".join(missing), "reason": "translation_echo", "box": regions[-1]["box"]})
        regions[-1]["status"] = "partial" if missing else "translated"
        for strip in strips:
            page.add_redact_annot(strip, fill=False, cross_out=False)
        color = pdf.sRGB_to_pdf(dominant["color"])
        if color not in writers:
            writers[color] = pdf.TextWriter(page.rect * page.derotation_matrix)
        size, rows = fit
        target_box = pdf.Rect()
        for x, baseline, row, ink in rows:
            writers[color].append((x, baseline), row, font=font, fontsize=size)
            placed_ink.append(ink)
            target_box |= ink
        regions[-1]["ja_box"] = fractional_box(target_box, page)
    if writers:
        page.apply_redactions(images=pdf.PDF_REDACT_IMAGE_NONE, graphics=pdf.PDF_REDACT_LINE_ART_NONE,
                              text=pdf.PDF_REDACT_TEXT_REMOVE)
        for color, writer in writers.items():
            writer.write_text(page, color=color)
    return {"entries": entries, "regions": regions, "skipped": skipped, "warnings": warnings, "text": bool(all_lines)}
