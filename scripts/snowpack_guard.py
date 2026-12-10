"""Apply the recorded empty-column workaround for the verified SNOWPACK build."""
import hashlib
from pathlib import Path
import shutil


def with_empty_column_guard(command):
    """Wrap a SNOWPACK command with the guard for the verified executable build."""
    binary = Path(shutil.which('snowpack')).resolve()
    library = binary.parent.parent/'lib/libsnowpack.so.3.7.0'
    expected_hash = 'f1c11a0ac7e3c9b88810370f0e012f946a5b70073879a400f6f751cde897908f'
    if hashlib.sha256(library.read_bytes()).hexdigest() != expected_hash:
        raise RuntimeError('The empty-column guard is specific to the recorded SNOWPACK build; review before running.')
    numerical_guard = str(Path(__file__).resolve().parent / 'numerics/empty_snow_vapour_guard.gdb')
    command = ['gdb', '-batch', '-x', numerical_guard, '--args', str(binary), *command[1:]]
    return command, numerical_guard
