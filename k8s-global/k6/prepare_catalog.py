"""Build a separate catalogue for a scheduled k6 run. Never edit the live file."""

import json
from pathlib import Path

import yaml


HERE = Path(__file__).resolve().parent


def build_catalog():
    original = json.loads((HERE.parent / "catalog/events.json").read_text(encoding="utf-8"))
    local = HERE.parents[1] / "k8s/catalog/events-configmap.yaml"
    events = json.loads(yaml.safe_load(local.read_text(encoding="utf-8"))["data"]["events.json"])
    reserved = set(range(101, 151))
    if any(item["id"] in reserved for item in original):
        raise ValueError("Global catalogue already uses IDs 101–150")
    tests = [item for item in events if item["id"] in reserved]
    if len(tests) != len(reserved) or {item["id"] for item in tests} != reserved:
        raise ValueError("Missing or repeated k6 event IDs")
    for event in tests:
        key = event["id"]
        name, stock = ("Carga", 200000) if key <= 120 else ("Saga", 20)
        if event["name"] != f"k6 {name} {key}" or event["total_tickets"] != stock:
            raise ValueError(f"Unexpected k6 event {key}")
        event["description"] = "Reservado para testes k6"
    return original + tests


if __name__ == "__main__":
    catalog = build_catalog()
    with (HERE / "events-k6.json").open("x", encoding="utf-8") as output:
        json.dump(catalog, output, ensure_ascii=False, indent=2)
        output.write("\n")
