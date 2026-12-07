"""Target inventory: which silos exist and in which wave they roll out."""
import json
import os
from dataclasses import dataclass
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
INVENTORY_FILE = ROOT / "inventory.yaml"


@dataclass(frozen=True)
class Silo:
    name: str
    tenant: str
    wave: int
    region: str


def load_inventory(path: Path | None = None) -> list[Silo]:
    path = path or INVENTORY_FILE
    data = yaml.safe_load(path.read_text())
    silos = [Silo(s["name"], s["tenant"], int(s["wave"]), s["region"]) for s in data["silos"]]

    # Validate early: a bad inventory must fail loudly, never deploy to the wrong place.
    names = [s.name for s in silos]
    if len(names) != len(set(names)):
        raise ValueError(f"duplicate silo names in {path.name}: {names}")

    return sorted(silos, key=lambda s: (s.wave, s.name))


def get_silo(name: str) -> Silo:
    for s in load_inventory():
        if s.name == name:
            return s
    raise KeyError(f"silo {name!r} is not in the inventory")


def add_silo(silo: Silo, path: Path | None = None) -> bool:
    """Append a silo to the inventory. Returns False if it is already there, identical.

    Appends text instead of re-dumping the YAML, so the file's comments survive.
    Safety: the new file is parsed back BEFORE it replaces the old one, and must
    contain exactly the old silos plus this one. Anything else (e.g. a value that
    smuggled in extra YAML) is refused and the inventory is left untouched.
    """
    path = path or INVENTORY_FILE
    current = load_inventory(path)
    for s in current:
        if s.name == silo.name:
            if s == silo:
                return False                       # idempotent: already registered
            raise ValueError(f"silo {silo.name!r} is already in the inventory with "
                             f"different settings: {s}")

    block = (f"\n  - name: {silo.name}\n"
             f"    tenant: {json.dumps(silo.tenant)}\n"   # quoted: JSON strings are valid YAML
             f"    wave: {int(silo.wave)}\n"
             f"    region: {silo.region}\n")
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(path.read_text().rstrip("\n") + "\n" + block)
    try:
        if set(load_inventory(tmp)) != set(current) | {silo}:
            raise ValueError(f"refusing to write inventory: {silo} did not round-trip safely")
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    os.replace(tmp, path)                          # atomic: readers see old or new, never half
    return True
