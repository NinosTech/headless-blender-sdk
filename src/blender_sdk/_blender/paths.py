"""Avoid writing process-local directories into Blender's saved data."""

from pathlib import Path

import bpy


def replace_path(owner, field, value):
    # Blender serializes some entire fixed-length C buffers. Writing a shorter
    # string alone can leave bytes from the previous path after the NUL.
    capacity = owner.bl_rna.properties[field].length_max
    blank = b"." if isinstance(value, bytes) else "."
    setattr(owner, field, blank * (capacity - 1))
    setattr(owner, field, value)


def reset_browser_paths():
    # The default Shading workspace includes a file browser pointed at HOME.
    for screen in bpy.data.screens:
        for area in screen.areas:
            for space in area.spaces:
                if space.type == "FILE_BROWSER" and space.params:
                    replace_path(space.params, "directory", b"//")


def localize_append_paths():
    # Appended materials and images can retain weak links to staging files.
    # These are provenance hints, independent of linked library dependencies.
    for item in bpy.data.user_map():
        ref = item.library_weak_reference
        if ref and ref.filepath:
            path = Path(ref.filepath)
            if path.name == "meshes.blend" and len(path.parent.name) == 64:
                replace_path(
                    ref, "filepath", f"//assets/{path.parent.name}/meshes.blend"
                )


def clean_png(path):
    """Remove Blender's text and EXIF stamps without re-encoding the pixels."""
    output = path.with_suffix(".clean")
    with path.open("rb") as source, output.open("wb") as dest:
        dest.write(source.read(8))
        while header := source.read(8):
            length = int.from_bytes(header[:4], "big") + 4  # include CRC
            if header[4:] in {b"tEXt", b"iTXt", b"zTXt", b"eXIf"}:
                source.seek(length, 1)
            else:
                dest.write(header)
                dest.write(source.read(length))
    output.replace(path)
