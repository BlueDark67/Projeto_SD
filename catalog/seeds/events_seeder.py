import argparse
import json
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from pydantic import ValidationError
from model.event import Event
from factories.event_factory import EventFactory


EVENTS_FILE_PATH = (
    Path(__file__).resolve().parents[1] / "data" / "events.json"
)

def has_valid_events(file_path: Path, min_count: int) -> bool:
    try:
        data = json.loads(file_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError):
        return False

    if not isinstance(data, list) or len(data) < min_count:
        return False

    try:
        events = [Event.model_validate(item) for item in data]
    except ValidationError:
        return False

    ids = [event.id for event in events]

    return len(ids) == len(set(ids))


def seed_events(
    *,
    count: int = 100,
    min_count: int = 10,
    seed: int | None = None,
    reference_date: datetime | None = None,
    file_path: Path = EVENTS_FILE_PATH,
) -> bool:
    """Devolve True se gerar dados, False se preservar os existentes."""

    if min_count <= 0:
        raise ValueError("O mínimo de eventos deve ser positivo")

    if count < min_count:
        raise ValueError(
            "A quantidade a gerar deve ser igual ou superior ao mínimo"
        )

    if has_valid_events(file_path, min_count):
        return False

    factory = EventFactory(
        seed=seed,
        reference_date=reference_date,
    )

    events = [
        factory.create(event_id=event_id)
        for event_id in range(1, count + 1)
    ]

    data = [event.model_dump(mode="json") for event in events]
    content = json.dumps(data, ensure_ascii=False, indent=2)

    file_path.parent.mkdir(parents=True, exist_ok=True)

    # Escrever primeiro num temporário, sem truncar o destino.
    temporary_path = None

    try:
        with NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=file_path.parent,
            prefix="events-",
            suffix=".tmp",
            delete=False,
        ) as file:
            temporary_path = Path(file.name)
            file.write(content)
            file.write("\n")

        # O temporário já está fechado, importante no Windows.
        temporary_path.replace(file_path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)

    return True

def main():
    parser = argparse.ArgumentParser(
        description="Gerar eventos se o ficheiro não existir ou não cumprir o mínimo de dados válidos."
    )
    parser.add_argument("--min-count", type=int, default=20)
    parser.add_argument("--count", type=int, default=100)
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument(
        "--reference-date",
        type=datetime.fromisoformat,
        default=None,
        help="Data ISO 8601 com fuso horário.",
    )

    args = parser.parse_args()

    if args.min_count <= 0:
        parser.error("--min-count deve ser positivo")

    if args.count < args.min_count:
        parser.error("--count deve ser igual ou superior a --min-count")

    created = seed_events(
        count=args.count,
        min_count=args.min_count,
        seed=args.seed,
        reference_date=args.reference_date,
    )

    if created:
        print(f"Criados {args.count} eventos em {EVENTS_FILE_PATH}")
    else:
        print(f"Ficheiro existente preservado: {EVENTS_FILE_PATH}")


if __name__ == "__main__":
    main()