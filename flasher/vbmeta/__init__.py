"""Pure-Python AVB 2.0 vbmeta image builder and verifier."""

from .make_vbmeta import (
    AVB_FLAG_HASHTREE_DISABLED,
    AVB_FLAG_VERITY_DISABLED,
    AVB_FLAGS_DISABLED_ALL,
    AVB_FLAGS_OFFSET,
    AVB_MAGIC,
    AVB_VBMETA_BLOCK_SIZE,
    AVB_VBMETA_IMAGE_HEADER_SIZE,
    AVB_VERSION_MAJOR,
    AVB_VERSION_MINOR,
    DEFAULT_RELEASE_STRING,
    build_vbmeta_bytes,
    create_vbmeta,
    generate_vbmeta,
    make_vbmeta,
    parse_vbmeta_header,
    write_vbmeta_image,
)

__all__ = [
    "AVB_FLAG_HASHTREE_DISABLED",
    "AVB_FLAG_VERITY_DISABLED",
    "AVB_FLAGS_DISABLED_ALL",
    "AVB_FLAGS_OFFSET",
    "AVB_MAGIC",
    "AVB_VBMETA_BLOCK_SIZE",
    "AVB_VBMETA_IMAGE_HEADER_SIZE",
    "AVB_VERSION_MAJOR",
    "AVB_VERSION_MINOR",
    "DEFAULT_RELEASE_STRING",
    "build_vbmeta_bytes",
    "create_vbmeta",
    "generate_vbmeta",
    "make_vbmeta",
    "parse_vbmeta_header",
    "write_vbmeta_image",
]
