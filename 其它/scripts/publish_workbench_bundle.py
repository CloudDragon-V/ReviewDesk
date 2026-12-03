"""Copy a verified staged bundle into the flat version directory without touching old nested apps."""

import argparse
import hashlib
import json
from pathlib import Path
import shutil

from archive_workbench import BUNDLE_ITEMS, OTHER, RUNTIME, portable_paths
from prepare_standalone_python import _no_links


def publish_bundle(staged: Path, destination: Path = RUNTIME) -> dict:
    """Add current payload files only; refuse conflicting files and never move/delete prior runs."""
    staged, destination = staged.absolute(), destination.absolute()
    for path in (staged, destination):
        _no_links(path)
        if path.resolve() == OTHER.resolve() or not path.resolve().is_relative_to(OTHER.resolve()):
            raise ValueError('Publication must remain inside this workspace.')
    if staged.resolve() == destination.resolve() or staged.resolve().is_relative_to(destination.resolve()):
        raise ValueError('Build staging must be separate from the live version directory.')
    if {path.name for path in staged.iterdir()} != BUNDLE_ITEMS:
        raise ValueError('The staged bundle contains unexpected root entries.')
    paths = portable_paths(staged)
    expected = {path.relative_to(staged).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}
    for name in BUNDLE_ITEMS:
        target = destination / name
        _no_links(target)
        if target.is_file():
            if name not in expected or hashlib.sha256(target.read_bytes()).hexdigest() != expected[name]:
                raise ValueError(f'An existing flat payload differs; it was left untouched: {name}')
        elif target.exists():
            for present in target.rglob('*'):
                _no_links(present)
                if present.is_file():
                    relative = present.relative_to(destination).as_posix()
                    if relative not in expected or hashlib.sha256(present.read_bytes()).hexdigest() != expected[relative]:
                        raise ValueError(f'An existing flat payload differs; it was left untouched: {relative}')
    destination.mkdir(parents=True, exist_ok=True)
    # Publish the executable last, after all resources and dependent DLLs are complete.
    for source in sorted(paths, key=lambda path: path.name == 'ReviewDeskReading.exe'):
        relative = source.relative_to(staged)
        target = destination / relative
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            _no_links(target)
            shutil.copy2(source, target)
        if hashlib.sha256(target.read_bytes()).hexdigest() != expected[relative.as_posix()]:
            raise RuntimeError(f'Published payload does not match staging: {relative}')
    return {'destination': str(destination), 'files': len(paths), 'current_entry': 'ReviewDeskReading.exe',
            'legacy_nested_directory_preserved': (destination / 'ReviewDeskReading').exists(),
            'processes_stopped': False, 'files_removed': False}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(publish_bundle(args.bundle), ensure_ascii=False))


if __name__ == '__main__':
    main()
