"""Private bounded uploads. Original receipt bytes are retained for human verification."""
import hashlib
import io
import secrets
import warnings
from pathlib import Path

from fastapi import UploadFile
from PIL import Image, UnidentifiedImageError
from pypdf import PdfReader
from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject

from app.core.config import settings
from app.core.errors import DomainError, require

MAX_BYTES = 8 * 1024 * 1024
Image.MAX_IMAGE_PIXELS = 16_000_000


def validate_pdf(data: bytes) -> None:
    try:
        reader = PdfReader(io.BytesIO(data), strict=True)
        require(not reader.is_encrypted and 0 < len(reader.pages) <= 10, "INVALID_PDF", "PDF sahifalari noto‘g‘ri", 415)
        visited: set[tuple[int, int]] = set()
        count = 0
        forbidden = {"/JavaScript", "/JS", "/OpenAction", "/AA", "/EmbeddedFiles", "/RichMedia", "/Launch", "/AcroForm", "/XFA", "/URI", "/SubmitForm", "/GoToR", "/Filespec"}

        def walk(obj, depth: int = 0) -> None:
            nonlocal count
            count += 1
            require(count < 10000 and depth < 50, "INVALID_PDF", "PDF juda murakkab", 415)
            if isinstance(obj, IndirectObject):
                key = (obj.idnum, obj.generation)
                if key in visited:
                    return
                visited.add(key)
                walk(obj.get_object(), depth + 1)
            elif isinstance(obj, DictionaryObject):
                require(not forbidden.intersection(str(k) for k in obj), "UNSAFE_PDF", "Faol PDF fayli qabul qilinmaydi", 415)
                require(str(obj.get("/S", "")) not in forbidden, "UNSAFE_PDF", "Faol PDF fayli qabul qilinmaydi", 415)
                for value in obj.values():
                    walk(value, depth + 1)
            elif isinstance(obj, ArrayObject):
                for value in obj:
                    walk(value, depth + 1)

        walk(reader.trailer)
    except DomainError:
        raise
    except Exception:
        raise DomainError("INVALID_PDF", "PDF fayli o‘qilmadi", 415) from None


async def validate(file: UploadFile, images_only: bool = False) -> tuple[bytes, str, str]:
    chunks = []
    size = 0
    while chunk := await file.read(65536):
        size += len(chunk)
        require(size <= MAX_BYTES, "UPLOAD_TOO_LARGE", "Fayl 8 MiB dan katta", 413)
        chunks.append(chunk)
    data = b"".join(chunks)
    require(bool(data), "EMPTY_FILE", "Fayl bo‘sh", 415)
    if data.startswith(b"%PDF-") and not images_only:
        validate_pdf(data)
        return data, "application/pdf", "pdf"
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as im:
                require(im.format in ({"JPEG", "PNG", "WEBP"} if images_only else {"JPEG", "PNG"}), "INVALID_IMAGE", "Rasm formati qabul qilinmaydi", 415)
                require(im.width <= 8000 and im.height <= 8000 and im.width * im.height <= 16_000_000, "IMAGE_TOO_LARGE", "Rasm o‘lchami katta", 413)
                fmt = im.format
                im.verify()
            with Image.open(io.BytesIO(data)) as im:
                im.load()
                if images_only:
                    output = io.BytesIO()
                    im.convert("RGB").save(output, "JPEG", quality=90)
                    return output.getvalue(), "image/jpeg", "jpg"
        return data, "image/jpeg" if fmt == "JPEG" else "image/png", "jpg" if fmt == "JPEG" else "png"
    except DomainError:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise DomainError("INVALID_FILE", "Fayl haqiqiy JPEG/PNG yoki xavfsiz PDF emas", 415) from None


def store(data: bytes, extension: str) -> tuple[str, str]:
    root = settings().storage_path.resolve()
    root.mkdir(parents=True, exist_ok=True)
    name = secrets.token_hex(24) + "." + extension
    with (root / name).open("xb") as handle:
        handle.write(data)
    return name, hashlib.sha256(data).hexdigest()


def try_resolve(name: str | None) -> Path | None:
    if not name or Path(name).name != name or name in {".", ".."}:
        return None
    root = settings().storage_path.resolve()
    path = (root / name).resolve()
    return path if path.parent == root and path.is_file() else None


def resolve(name: str) -> Path:
    path = try_resolve(name)
    require(path is not None, "NOT_FOUND", "Fayl topilmadi", 404)
    assert path is not None
    return path
