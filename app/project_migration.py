"""Bounded, offline inventory of a project archive; never executes uploaded code."""
import io
import stat
import zipfile
from pathlib import PurePosixPath

from app.script_import import MAX_BYTES, parse_file

MAX_ARCHIVE = 8 * 1024 * 1024
MAX_EXPANDED = 20 * 1024 * 1024
MAX_FILES = 200
# Deliberately do not guess that a native project XML or script is a recording.
SUPPORTED = {'.csv', '.tsv', '.xlsx', '.json'}


def inspect_archive(data):
    if not data or len(data) > MAX_ARCHIVE:
        raise ValueError('ZIP must be nonempty and at most 8 MiB')
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_FILES:
                raise ValueError('ZIP exceeds 200 entries')
            total = 0
            seen = set()
            for info in entries:
                name = info.filename
                path = PurePosixPath(name)
                if (not name or len(name) > 500 or '\\' in name or '\x00' in name or
                    path.is_absolute() or '..' in path.parts or (path.parts and ':' in path.parts[0])):
                    raise ValueError('ZIP contains an unsafe path')
                if name.casefold() in seen:
                    raise ValueError('ZIP contains duplicate paths')
                seen.add(name.casefold())
                mode = info.external_attr >> 16
                if stat.S_ISLNK(mode) or (stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR)):
                    raise ValueError('ZIP contains a link or special file')
                if info.flag_bits & 1:
                    raise ValueError('Encrypted ZIP entries are not supported')
                total += info.file_size
                if total > MAX_EXPANDED:
                    raise ValueError('ZIP expands beyond 20 MiB')
                if info.file_size > 1024 * 1024 and info.file_size > info.compress_size * 100:
                    raise ValueError('ZIP entry has an excessive compression ratio')
            files = []
            parsed_steps = 0
            for info in entries:
                if info.is_dir():
                    continue
                row = {'path': info.filename, 'size': info.file_size, 'status': 'manual_review'}
                suffix = PurePosixPath(info.filename).suffix.lower()
                if suffix not in SUPPORTED:
                    row['reason'] = 'Native project files, scripts and other resources are not converted; manual review is required.'
                elif info.file_size > MAX_BYTES:
                    row['reason'] = 'File exceeds the 1 MiB parser limit; manual review is required.'
                elif parsed_steps >= 5000:
                    row['reason'] = 'Archive step preview limit reached; inspect remaining files separately.'
                else:
                    try:
                        preview = parse_file(info.filename, archive.read(info))
                    except Exception:
                        row['reason'] = 'Unable to parse this file safely; manual review is required.'
                        files.append(row)
                        continue
                    if parsed_steps + len(preview['steps']) > 5000:
                        row['reason'] = 'Archive step preview limit reached; inspect this file separately.'
                        files.append(row)
                        continue
                    parsed_steps += len(preview['steps'])
                    # Values from source files require explicit review, not automatic import.
                    if preview.pop('variable_suggestions', None):
                        row['variables_notice'] = 'Source variables found but not migrated; configure and review them manually.'
                    row['preview'] = preview
                    row['status'] = 'ready_for_test' if preview['can_save'] else 'manual_review'
                    if not preview['can_save']:
                        row['reason'] = 'Unsupported or invalid recording; inspect diagnostics.'
                files.append(row)
            return {'files': files, 'total_files': len(files),
                    'ready_recordings': sum(f['status'] == 'ready_for_test' for f in files),
                    'source_executed': False}
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError, OSError) as exc:
        raise ValueError('Invalid or unsupported ZIP archive') from exc
