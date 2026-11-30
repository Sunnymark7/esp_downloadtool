"""固件 ZIP 的共用有界解包；不执行包内脚本，不跟随链接或外部路径。"""

from pathlib import Path, PurePosixPath, PureWindowsPath
import stat
import zipfile


def extract_firmware_zip(
    path,
    directory,
    extensions,
    *,
    max_archive=64 << 20,
    max_total=128 << 20,
    max_member=32 << 20,
    max_files=128,
):
    path, root = Path(path), Path(directory).resolve()
    if path.stat().st_size > max_archive:
        raise ValueError("固件压缩包超过允许大小")
    with zipfile.ZipFile(path) as archive:
        members = archive.infolist()
        if len(members) > max_files or sum(m.file_size for m in members) > max_total:
            raise ValueError("ZIP 文件数量或解压总尺寸超限")
        seen, files = set(), []
        for info in members:
            name = info.filename.replace("\\", "/")
            relative = PurePosixPath(name)
            if (
                relative.is_absolute()
                or ".." in relative.parts
                or ":" in name
                or "\0" in name
            ):
                raise ValueError("ZIP 包含不安全路径")
            if stat.S_ISLNK(info.external_attr >> 16) or info.flag_bits & 1:
                raise ValueError("固件 ZIP 不支持链接或加密文件")
            if any(
                PureWindowsPath(p).is_reserved() or p.endswith((" ", "."))
                for p in relative.parts
            ):
                raise ValueError("ZIP 包含 Windows 保留或冲突文件名")
            if info.is_dir():
                continue
            key = str(relative).casefold()
            if key in seen:
                raise ValueError("ZIP 包含重复或大小写冲突文件名")
            seen.add(key)
            if (
                relative.suffix.lower() not in extensions
                and relative.name.casefold()
                not in {
                    "flash_args",
                    "download.config",
                }
            ):
                continue
            if info.file_size > max_member:
                raise ValueError(f"固件包单文件超过 {max_member >> 20} MiB")
            destination = root.joinpath(*relative.parts).resolve()
            if not destination.is_relative_to(root):
                raise ValueError("ZIP 文件路径超出固件目录")
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(archive.read(info))
            files.append(destination)
    return files
