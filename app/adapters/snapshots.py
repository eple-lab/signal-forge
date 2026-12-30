"""신호 묶음(Snapshot)을 JSON 파일로 저장하고 읽는다.

하는 일
1. id 형식을 검사해 폴더 밖에 쓰지 않는다.
2. 읽을 때 파일 이름과 안의 id가 같은지, 경로에 `..`이 없는지 확인한다.

근거: docs/03-data-and-api.md 파일

이력
2026-12-30  eple  처음 작성 — 저장과 읽기
"""
import re
from pathlib import Path

from app.domain.models import Snapshot

_ID = re.compile(r"snap-[A-Za-z0-9_-]{1,80}")


def save(snapshot: Snapshot, folder: Path) -> Path:
    if not _ID.fullmatch(snapshot.id):
        raise ValueError("잘못된 스냅샷 id")
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{snapshot.id}.json"
    path.write_text(snapshot.model_dump_json(indent=2), encoding="utf-8")
    return path


def load(path: Path) -> Snapshot:
    path = Path(path)
    if ".." in path.parts or path.suffix != ".json" or not _ID.fullmatch(path.stem):
        raise ValueError("잘못된 스냅샷 경로")
    snapshot = Snapshot.model_validate_json(path.read_text(encoding="utf-8"))
    if snapshot.id != path.stem:
        raise ValueError("스냅샷 id가 파일 이름과 다름")
    return snapshot
