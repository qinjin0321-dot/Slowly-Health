"""Recover an app-managed P03 backup into a new Windows desktop profile."""

import argparse
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from data_backup import DataBackups
from data_store import DatabaseStore, summarize_record
from desktop import AlreadyRunning, single_instance
from desktop_update import SHA256, atomic_copy, protected_path, read_json


DEVICE_SETTINGS = ('desktop-window.json', 'desktop-update.json', 'data-backup.json')


def existing_profile(path):
    profile = Path(path).resolve(strict=True)
    if not profile.is_dir():
        raise ValueError('请选择已有的慢一点档案目录。')
    return profile


def recovery_target(source, destination):
    candidate = Path(destination)
    if not candidate.name or candidate.name in {'.', '..'}:
        raise ValueError('请选择一个新的恢复目录。')
    parent = candidate.parent.resolve(strict=True)
    if not parent.is_dir():
        raise ValueError('恢复目录的上一级目录必须存在。')
    target = protected_path(parent, candidate.name)
    if target.exists() or target.is_relative_to(source):
        raise ValueError('请在原档案目录外选择一个还不存在的恢复目录。')
    return target


def recover_profile(source, destination, backup_id, digest):
    if sys.platform != 'win32':
        raise ValueError('离线恢复需要 Windows 桌面环境。')
    source = existing_profile(source)
    target = recovery_target(source, destination)
    if not SHA256.fullmatch(digest):
        raise ValueError('请输入备份预检返回的 SHA-256。')

    with single_instance(source):
        backups = DataBackups(source, DatabaseStore(source))
        with TemporaryDirectory(prefix='.slowly-recovery-', dir=target.parent) as staging_path:
            staging = Path(staging_path)
            store = DatabaseStore(staging)
            metadata, record = backups.restore_snapshot_into(backup_id, digest, store)
            timer = record.get('timer')
            if isinstance(timer, dict) and (timer.get('deadline') or timer.get('event') or timer.get('running')):
                paused = {**timer, 'deadline': None, 'event': None, 'running': False}
                store.save({**record, 'timer': paused}, expected_record=record)
            store.check_integrity()
            copied_settings = []
            unreadable_settings = []
            for name in DEVICE_SETTINGS:
                config = protected_path(source, name)
                if not config.is_file():
                    continue
                try:
                    read_json(config)
                except (OSError, ValueError):
                    unreadable_settings.append(name)
                    continue
                atomic_copy(config, staging / name)
                copied_settings.append(name)
            # Windows rename refuses to overwrite an existing destination.
            # Staging and destination share a parent and volume.
            staging.rename(target)
    return {'status': 'recovered', 'profile': str(target), 'backup': metadata,
            'statistics': summarize_record(record), 'copiedSettings': copied_settings,
            'unreadableSettings': unreadable_settings}


def main(argv=None):
    parser = argparse.ArgumentParser(description='从已校验备份恢复独立的慢一点档案。')
    parser.add_argument('--profile', type=Path, required=True, help='原档案目录')
    operations = parser.add_subparsers(dest='operation', required=True)
    operations.add_parser('list', help='查看可用于恢复的备份')
    preview = operations.add_parser('preview', help='校验备份并显示摘要')
    preview.add_argument('--backup-id', required=True, help='已选备份编号')
    apply = operations.add_parser('apply', help='将所选备份恢复到新的档案目录')
    apply.add_argument('--backup-id', required=True, help='已预检的备份编号')
    apply.add_argument('--sha256', required=True, help='预检取得的备份摘要')
    apply.add_argument('--destination', type=Path, required=True, help='现有父目录下尚未创建的恢复目录')
    args = parser.parse_args(argv)

    try:
        source = existing_profile(args.profile)
        if args.operation == 'apply':
            result = recover_profile(source, args.destination, args.backup_id, args.sha256.lower())
        else:
            backups = DataBackups(source, DatabaseStore(source))
            if args.operation == 'list':
                result = {'backups': backups.history()}
            else:
                metadata, digest, record = backups.preview(args.backup_id)
                result = {'backup': metadata, 'sha256': digest, 'statistics': summarize_record(record)}
    except AlreadyRunning:
        parser.exit(2, '请通过托盘退出占用原档案的慢一点，再执行离线恢复。\n')
    except OSError:
        parser.exit(2, '无法访问档案或生成恢复副本，请检查目录、权限和可用磁盘空间。\n')
    except ValueError as error:
        parser.exit(2, f'{error}\n')
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
