import fitz
import pytesseract
from PIL import Image
from pathlib import Path
from sqlalchemy.orm import Session
import io
import os
import re
import easyocr
from app.services.speaker_detection import detect_speaker_role
from app.core.config import settings
from PIL import ImageFilter, ImageEnhance
import langid
import numpy as np
import shutil
from app.core.models import Book, Page, PageText, Segment, Story, BookStatus, ProcessingStage, BookCharacter
# from app.services.ollama_cleaner import (
#     clean_text_with_ollama,
#     enrich_speakers_with_ollama,
#     detect_story_boundaries_with_ollama,
# )

tesseract_path = shutil.which("tesseract")
if tesseract_path:
    pytesseract.pytesseract.tesseract_cmd = tesseract_path
else:
    pytesseract.pytesseract.tesseract_cmd = r"C:\Program Files\Tesseract-OCR\tesseract.exe"

SUPPORTED_LANGUAGES = {"eng", "ind"}
MIN_TEXT_LENGTH = 20

def _detect_language(text: str) -> str:
    if not text or len(text.strip()) < 3:
        return "unknown"
    try:
        lang, confidence = langid.classify(text)
        if lang in ("id", "en"):
            return lang
        return "unknown"
    except Exception:
        return "unknown"

def _strip_leading_page_number(text: str) -> str:
    if not text:
        return text
    return re.sub(r'^\d{1,3}[\).]?\s+', '', text).strip()


def _is_decorative_segment(text: str) -> bool:
    words = text.split()
    if not words:
        return True

    if len(set(words)) == 1 and len(words) > 1:
        return True

    if text.isupper() and len(words) <= 3:
        return True

    upper_ratio = sum(1 for c in text if c.isupper()) / max(len([c for c in text if c.isalpha()]), 1)
    if upper_ratio > 0.8 and len(words) <= 2:
        return True

    if len(words) <= 3 and not re.search(r'[.!?]\s*$', text):
        return True

    avg_word_len = sum(len(w) for w in words) / len(words)
    if len(words) >= 4 and avg_word_len < 3.0:
        return True

    return False

_easyocr_reader = None

def _get_easyocr_reader():
    global _easyocr_reader
    if _easyocr_reader is None:
        try:
            _easyocr_reader = easyocr.Reader(['id', 'en'], gpu=True, verbose=False)
            print("[EasyOCR] Reader initialized with GPU=True")
        except Exception as e:
            print(f"[EasyOCR] GPU init failed ({e}), falling back to CPU")
            _easyocr_reader = easyocr.Reader(['id', 'en'], gpu=False, verbose=False)
    return _easyocr_reader

def _extract_text_from_page(pdf_page: fitz.Page) -> tuple[str, bool]:
    text = pdf_page.get_text("text").strip()
    if len(text) >= MIN_TEXT_LENGTH:
        return text, False

    mat = fitz.Matrix(2.0, 2.0)
    pix = pdf_page.get_pixmap(matrix=mat)
    img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)

    try:
        reader = _get_easyocr_reader()
        img_array = np.array(img)
        results = reader.readtext(img_array, detail=1, paragraph=False)
        results = _sort_easyocr_results(results, y_tolerance=15)

        valid_texts = [
            text for (_, text, conf) in results
            if conf > 0.3 and text.strip()
        ]
        easyocr_text = " ".join(valid_texts).strip()

        if len(easyocr_text) >= MIN_TEXT_LENGTH:
            return easyocr_text, True

        easyocr_short = easyocr_text
    except Exception:
        easyocr_short = ""

    try:
        data = pytesseract.image_to_data(
            img, lang="eng+ind",
            output_type=pytesseract.Output.DICT
        )
        words, confs = data["text"], data["conf"]
        valid_words = [
            w for w, c in zip(words, confs)
            if str(c).lstrip("-").isdigit() and int(c) > 30 and w.strip()
        ]
        tesseract_text = " ".join(valid_words).strip()
    except Exception:
        tesseract_text = ""

    if len(easyocr_short) >= len(tesseract_text):
        final_text = easyocr_short
    else:
        final_text = tesseract_text

    if len(final_text) < MIN_TEXT_LENGTH:
        try:
            mat_hd = fitz.Matrix(3.0, 3.0)
            pix_hd = pdf_page.get_pixmap(matrix=mat_hd)
            img_hd = Image.frombytes("RGB", [pix_hd.width, pix_hd.height], pix_hd.samples)
            img_hd = img_hd.convert("L")
            img_hd = img_hd.filter(ImageFilter.SHARPEN)
            img_hd = ImageEnhance.Contrast(img_hd).enhance(2.0)

            img_array_hd = np.array(img_hd.convert("RGB"))
            results_hd = _get_easyocr_reader().readtext(
                img_array_hd, detail=1, paragraph=False
            )
            results_hd = _sort_easyocr_results(results_hd, y_tolerance=15)
            hd_text = " ".join([
                t for (_, t, c) in results_hd if c > 0.2 and t.strip()
            ]).strip()

            if len(hd_text) > len(final_text):
                final_text = hd_text
        except Exception:
            pass

    return final_text or text, True

def _strip_trailing_page_number(text: str) -> str:
    if not text:
        return text
    return re.sub(r'(\s+\d{1,3}){1,2}\s*$', '', text).strip()


def _strip_stamp_noise(text: str) -> str:
    if not text:
        return text
    text = re.sub(r'\b(?:[A-Z]{2,}\b[\s.:&]*){2,}', ' ', text)
    text = re.sub(r'[ \t]{2,}', ' ', text).strip()
    return text

def _split_into_segments(text: str, language: str) -> list[str]:
    lines = [l.strip() for l in text.split('\n') if l.strip()]

    if len(text) < 150 and len(lines) >= 2:
        cleaned_lines = [
            _strip_trailing_page_number(_strip_stamp_noise(_strip_leading_page_number(_strip_midsentence_page_number(l))))
            for l in lines
        ]
        return [l for l in cleaned_lines if len(l) > 3 and not _is_decorative_segment(l)]

    if len(text) < 200 and len(lines) == 1:
        words = text.split()
        if len(words) >= 8:
            mid = len(words) // 2
            search_range = max(2, len(words) // 5)

            best_split = None
            for i in range(mid - search_range, mid + search_range + 1):
                if i < 4 or i > len(words) - 4:
                    continue
                first = " ".join(words[:i])
                second = " ".join(words[i:])
                lang1 = _detect_language(first)
                lang2 = _detect_language(second)
                if lang1 != lang2 and lang1 != "unknown" and lang2 != "unknown":
                    best_split = (first, second)
                    break

            if best_split:
                cleaned = [
                    _strip_trailing_page_number(_strip_stamp_noise(_strip_leading_page_number(_strip_midsentence_page_number(p))))
                    for p in best_split
                ]
                result = [p for p in cleaned if len(p) > 3 and not _is_decorative_segment(p)]
                if len(result) == 2:
                    return result

    parts = re.split(r'(?<=[.!?])\s+', text)
    cleaned_parts = [
        _strip_trailing_page_number(_strip_stamp_noise(_strip_leading_page_number(_strip_midsentence_page_number(p.strip()))))
        for p in parts
    ]
    return [
        p
        for p in cleaned_parts
        if len(p) > 5 and not _is_decorative_segment(p)
    ]

_QUANTITY_INDICATOR_WORDS = {
    "ada", "sebanyak", "berjumlah", "hanya", "sekitar", "kurang", "lebih",
    "umur", "usia", "berusia", "tahun", "hari", "bulan", "minggu", "jam",
    "kali", "buah", "orang", "ekor", "butir",
    "about", "around", "only", "nearly", "almost", "aged", "age",
    "years", "days", "months", "weeks", "hours", "times",
}

_MIDSENTENCE_NUMBER_PATTERN = re.compile(r'(\b[a-zA-Z\-]+)\s+(\d{1,2})\s+(?=[a-zA-Z])')


def _strip_midsentence_page_number(text: str) -> str:
    if not text:
        return text

    def _replace(match: re.Match) -> str:
        preceding_word = match.group(1)
        if preceding_word.lower() in _QUANTITY_INDICATOR_WORDS:
            return match.group(0)
        return f"{preceding_word} "

    return _MIDSENTENCE_NUMBER_PATTERN.sub(_replace, text)

def _extract_page_image(pdf_page: fitz.Page, output_dir: Path, book_id: int, page_num: int) -> str | None:
    try:
        mat = fitz.Matrix(1.5, 1.5)
        pix = pdf_page.get_pixmap(matrix=mat)
        img_dir = output_dir / "page_images" / str(book_id)
        img_dir.mkdir(parents=True, exist_ok=True)
        img_path = img_dir / f"page_{page_num:04d}.png"
        pix.save(str(img_path))
        return str(img_path)
    except Exception:
        return None
    
def _extract_thumbnail(pdf_page: fitz.Page, output_dir: Path, book_id: int) -> str | None:
    try:
        mat = fitz.Matrix(0.5, 0.5)
        pix = pdf_page.get_pixmap(matrix=mat)
        thumb_dir = output_dir / "thumbnails"
        thumb_dir.mkdir(parents=True, exist_ok=True)
        thumb_path = thumb_dir / f"{book_id}.jpg"
        img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        img.save(str(thumb_path), "JPEG", quality=70)
        return str(thumb_path)
    except Exception:
        return None

def _clean_text(text: str) -> str:
    if not text:
        return text

    text = text.replace("\r\n", "\n").replace("\r", "\n")

    lines = text.split("\n")
    merged = []
    for line in lines:
        line = line.strip()
        if not line:
            merged.append("")
            continue
        if merged and merged[-1] and not re.search(r"[.!?:]\s*$", merged[-1]):
            merged[-1] += " " + line
        else:
            merged.append(line)

    text = "\n".join(merged)
    text = re.sub(r"\n{3,}", "\n\n", text)

    clean_lines = []
    for line in text.split("\n"):
        if not line.strip():
            clean_lines.append(line)
            continue

        alpha_ratio = sum(c.isalpha() for c in line) / max(len(line), 1)
        if len(line.strip()) < 10 and alpha_ratio < 0.5:
            continue

        line = re.sub(r'^[\s;$\/\\|*#@!0-9i—\-]+\s*', "", line)
        line = re.sub(r'([.!?])\s+[a-zA-Z]{1,2}\s*$', r'\1', line)
        line = re.sub(r'\s+[-—]\s+[\d]+\s+[\d\-]+\s*', ' ', line)
        line = re.sub(r'\b[A-Z][a-z]?\b\s+(?=[a-z])', '', line)
        line = re.sub(r'\s+[a-zA-Z]{1,2}\s+(?=[A-Z])', ' ', line)
        line = re.sub(r'[ \t]{2,}', ' ', line).strip()

        if line:
            clean_lines.append(line)

    text = "\n".join(clean_lines)
    text = text.strip()
    text = re.sub(r'([^\n])\n\n([^\n])', r'\1 \2', text)
    text = re.sub(r'[^\x00-\x7F\u00C0-\u024F\u1E00-\u1EFF\u2018\u2019\u201C\u201D]', '', text)
    text = re.sub(r'[ \t]{2,}', ' ', text).strip()
    text = re.sub(r'\s+\d[\d\s]{0,6}[a-z]{0,3}\s+(?=[a-z])', ' ', text)
    text = re.sub(r'\s+[\$\\\/\|@#]\s+', ' ', text)
    text = re.sub(r'\b[A-Z]{1,3},?\s+(?=[a-z])', '', text)
    text = re.sub(r'[ \t]{2,}', ' ', text).strip()
    text = re.sub(r'^[A-Z]\d+[,.\s]+\s*', '', text).strip()
    text = re.sub(r'^\d+\s+', '', text).strip()

    return text

def _sort_easyocr_results(ocr_results: list, y_tolerance: int = 15) -> list:
    if not ocr_results:
        return []

    def get_center_y(bbox) -> float:
        ys = [point[1] for point in bbox]
        return sum(ys) / len(ys)

    def get_left_x(bbox) -> float:
        return min(point[0] for point in bbox)

    items = [
        {
            "bbox": bbox,
            "text": text,
            "conf": conf,
            "cy": get_center_y(bbox),
            "x": get_left_x(bbox),
        }
        for bbox, text, conf in ocr_results
    ]

    items.sort(key=lambda i: i["cy"])

    rows: list[list[dict]] = []
    for item in items:
        placed = False
        for row in rows:
            row_cy = sum(r["cy"] for r in row) / len(row)
            if abs(item["cy"] - row_cy) <= y_tolerance:
                row.append(item)
                placed = True
                break
        if not placed:
            rows.append([item])

    rows.sort(key=lambda row: sum(r["cy"] for r in row) / len(row))
    for row in rows:
        row.sort(key=lambda r: r["x"])

    sorted_results = [
        (item["bbox"], item["text"], item["conf"])
        for row in rows
        for item in row
    ]
    return sorted_results

def _should_fallback_to_llm(raw_text: str, cleaned_text: str) -> bool:
    if not raw_text:
        return False

    if not cleaned_text:
        return True

    if len(cleaned_text) < 30 and len(raw_text) >= 30:
        return True

    if len(cleaned_text) < len(raw_text) * 0.7:
        return True

    noise_chars = sum(
        1 for c in cleaned_text if not (c.isalnum() or c.isspace() or c in ".,!?;:'\"-()[]")
    )
    noise_ratio = noise_chars / max(len(cleaned_text), 1)
    return noise_ratio > 0.08


def _create_fallback_story(book_id: int, book: Book, total_pages: int, db: Session) -> None:
    existing = db.query(Story).filter(Story.book_id == book_id).count()
    if existing == 0:
        fallback_story = Story(
            book_id=book_id,
            title=(book.title_id or book.title_en or "Untitled") if book else "Untitled",
            order_index=0,
            start_page=1,
            end_page=total_pages,
            auto_detected=False,
        )
        db.add(fallback_story)
        db.commit()


def _populate_default_characters(book_id: int, db: Session) -> None:
    stories = db.query(Story).filter_by(book_id=book_id).order_by(Story.order_index).all()

    existing = db.query(BookCharacter).filter_by(book_id=book_id).all()
    existing_keys = {(c.story_id, c.name.lower()) for c in existing}

    if len(stories) <= 1:
        pages = db.query(Page).filter(Page.book_id == book_id).all()
        speakers: set[str] = set()
        for page in pages:
            for seg in page.segments:
                if seg.speaker_role:
                    speakers.add(seg.speaker_role.strip())

        for speaker in speakers:
            key = (None, speaker.lower())
            if key not in existing_keys:
                db.add(BookCharacter(book_id=book_id, story_id=None, name=speaker, pitch_category="sedang"))

        db.commit()
        return

    # buku multi-story
    for story in stories:
        pages = db.query(Page).filter(
            Page.book_id == book_id,
            Page.page_number >= story.start_page,
            Page.page_number <= story.end_page,
        ).all()

        speakers: set[str] = set()
        for page in pages:
            for seg in page.segments:
                if seg.speaker_role:
                    speakers.add(seg.speaker_role.strip())

        for speaker in speakers:
            key = (story.id, speaker.lower())
            if key not in existing_keys:
                db.add(BookCharacter(book_id=book_id, story_id=story.id, name=speaker, pitch_category="sedang"))

    db.commit()

def _kabari_n8n(book_id: int) -> None:
    """Kabari n8n RoboBook (Kelompok 114) bahwa buku siap divektorisasi. Gagal = diam saja, n8n juga cek tiap 2 menit."""
    url = os.getenv("N8N_BUKU_SIAP_URL", "http://host.docker.internal:5678/webhook/buku-siap")
    if not url:
        return
    try:
        import requests
        requests.post(url, json={"book_id": book_id}, timeout=3)
    except Exception as e:
        print(f"[n8n] Gagal mengabari buku {book_id}: {e}")


def process_pdf(book_id: int, db: Session) -> None:
    book = db.get(Book, book_id)
    if not book:
        raise ValueError(f"Book {book_id} not found")

    upload_dir = Path(settings.upload_dir)

    try:
        book.status = BookStatus.PROCESSING
        book.processing_stage = ProcessingStage.UPLOAD
        db.commit()

        old_pages = db.query(Page).filter(Page.book_id == book_id).all()
        for p in old_pages:
            db.query(Segment).filter(Segment.page_id == p.id).delete()
            db.query(PageText).filter(PageText.page_id == p.id).delete()
        db.query(Page).filter(Page.book_id == book_id).delete()
        db.query(Story).filter(Story.book_id == book_id).delete()
        db.commit()

        pdf_path = Path(book.pdf_path)
        if not pdf_path.exists():
            raise FileNotFoundError(f"PDF tidak ditemukan: {pdf_path}")

        doc = fitz.open(str(pdf_path))
        book.total_pages = len(doc)
        book.current_page = 0
        db.commit()

        book.processing_stage = ProcessingStage.OCR
        db.commit()

        for page_num, pdf_page in enumerate(doc, start=1):
            book.processing_stage = ProcessingStage.EXTRACTING
            book.current_page = page_num
            db.commit()

            image_path = _extract_page_image(pdf_page, upload_dir, book_id, page_num)

            if page_num == 1:
                book.cover_image = image_path
                book.thumbnail_image = _extract_thumbnail(pdf_page, upload_dir, book_id)
                db.commit()

            page = Page(
                book_id=book_id,
                page_number=page_num,
                image_path=image_path,
            )
            db.add(page)
            db.flush()

            if page_num == 1:
                page_text = PageText(
                    page_id=page.id,
                    language="unknown",
                    raw_text="",
                    cleaned_text="",
                )
                db.add(page_text)

                segment = Segment(
                    page_id=page.id,
                    order_index=0,
                    text="-",
                    language="unknown",
                    speaker_role="Narator",
                )
                db.add(segment)
                continue

            book.processing_stage = ProcessingStage.OCR
            db.commit()

            raw_text, via_ocr = _extract_text_from_page(pdf_page)
            cleaned = _clean_text(raw_text) if raw_text else ""

            language = _detect_language(cleaned) if cleaned else "unknown"

            page_text = PageText(
                page_id=page.id,
                language=language,
                raw_text=raw_text or "",
                cleaned_text=cleaned,
            )
            db.add(page_text)

            book.processing_stage = ProcessingStage.SEGMENTING
            db.commit()

            segments = _split_into_segments(cleaned, language) if cleaned else []
            if not segments:
                segments = ["-"]

            seg_dicts = [
                {"index": idx, "text": seg_text}
                for idx, seg_text in enumerate(segments)
            ]

            speaker_map = {s["index"]: s.get("speaker", "Narator") for s in seg_dicts}

            in_dialogue = False
            last_known_speaker = None
            for idx, seg_text in enumerate(segments):
                seg_language = _detect_language(seg_text) if seg_text != "-" else "unknown"
                if seg_language == "unknown":
                    seg_language = language

                ollama_speaker = speaker_map.get(idx)
                if ollama_speaker and ollama_speaker != "Narator":
                    speaker_role = ollama_speaker
                    in_dialogue = False
                    last_known_speaker = ollama_speaker
                else:
                    speaker_role, in_dialogue, last_known_speaker = detect_speaker_role(
                        seg_text, in_dialogue, last_known_speaker
                    )

                segment = Segment(
                    page_id=page.id,
                    order_index=idx,
                    text=seg_text,
                    language=seg_language,
                    speaker_role=speaker_role,
                )
                db.add(segment)
        db.commit()

        book.processing_stage = ProcessingStage.SEGMENTING
        db.commit()
        
        _create_fallback_story(book_id, book, book.total_pages, db)
        _populate_default_characters(book_id, db)

        book.status = BookStatus.READY
        book.processing_stage = None
        book.current_page = book.total_pages
        book.processing_error = None
        db.commit()
        _kabari_n8n(book_id)

    except Exception as e:
        db.rollback()
        book.status = BookStatus.FAILED
        book.processing_error = str(e)
        db.commit()
        raise