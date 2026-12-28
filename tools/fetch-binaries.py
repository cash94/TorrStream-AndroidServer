"""
Готовит всё, что едет в APK, кроме Node (его кладёт tools/fetch-node.py):

  python tools/fetch-binaries.py [--server-src C:/TorrStream --rust-dist <папка сборок>]

- сервер TorrStream: rust/<процессор>/torrstream (сборки TorrStream-android-* из релиза
  cash94/TorrStream), server.js — запускающий их tools/launcher.js, и node/ — сервер на
  Node (server.js, lib/, routes/… и рабочие зависимости) на случай, если сборка на
  устройстве не запустится, — архивом server/TorrStream-android-server.zip в этом
  репозитории, рядом server/version.json (версия, sha256). Его же берёт кнопка
  «Обновить сервер» (ServerUpdater) и CI. С --server-src архив собирается заново
  из исходников (cash94/TorrStream), без него — берётся уже лежащий.
  В APK он едет как app/src/main/assets/server.zip; приложение распаковывает его
  при первом запуске новой версии и запускает node server.js;
- ffmpeg и ffprobe: сборка NDK под bionic из релиза ffmpeg-<версия> этого репозитория
  (workflow .github/workflows/ffmpeg.yml) → app/src/main/jniLibs/<abi>/lib{ffmpeg,ffprobe}.so.

Сборки для обычного Linux (pkg/musl для Node, glibc для ffmpeg) на Android в процессе
приложения не работают: фильтр системных вызовов (seccomp) убивает их SIGSYS (код 159).
"""
import argparse
import datetime
import hashlib
import json
import re
import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JNI = os.path.join(ROOT, 'app', 'src', 'main', 'jniLibs')
ASSETS = os.path.join(ROOT, 'app', 'src', 'main', 'assets')
WORK = os.path.join(ROOT, 'build', 'binaries')
SERVER_DIR = os.path.join(ROOT, 'server')
SERVER_ZIP = os.path.join(SERVER_DIR, 'TorrStream-android-server.zip')

REPO = 'cash94/TorrStream-AndroidServer'
ESBUILD_VERSION = '0.28.2'
ABIS = ['arm64-v8a', 'armeabi-v7a', 'x86_64']
# Что из исходников сервера нужно для запуска (как scripts в package.json → pkg)
SERVER_FILES = ['server.js', 'module-loader.js', 'windows-pause.js', 'package.json', 'package-lock.json']
SERVER_DIRS = ['lib', 'middleware', 'services', 'routes', 'workers', 'admin']
# Сборки сервера 2.x: папка в архиве → файл из релиза
RUST = {'arm64': 'TorrStream-android-arm64', 'armv7': 'TorrStream-android-armv7'}


def github_token():
    token = os.environ.get('GITHUB_TOKEN')
    if token:
        return token
    out = subprocess.run(['git', 'credential', 'fill'], input='protocol=https\nhost=github.com\n\n',
                         capture_output=True, text=True).stdout
    for line in out.splitlines():
        if line.startswith('password='):
            return line.split('=', 1)[1]
    sys.exit('нет токена GitHub (GITHUB_TOKEN или git credential)')


def github_get(url, token, binary=False):
    req = urllib.request.Request(url, headers={
        'Authorization': 'token ' + token,
        'Accept': 'application/octet-stream' if binary else 'application/vnd.github+json',
    })
    with urllib.request.urlopen(req) as r:
        return r.read()


def bundle_server(src, rust_dist):
    top = os.path.join(WORK, 'server')
    shutil.rmtree(top, ignore_errors=True)
    stage = os.path.join(top, 'node')
    os.makedirs(stage)
    for f in SERVER_FILES:
        path = os.path.join(src, f)
        # Пустой package-lock.json (бывает в рабочей копии) npm ci не примет
        if os.path.exists(path) and os.path.getsize(path) > 2:
            shutil.copy2(path, stage)
    for d in SERVER_DIRS:
        shutil.copytree(os.path.join(src, d), os.path.join(stage, d))
    minify_server(stage)
    version = bundle_rust(top, src, rust_dist)
    # С lock-файлом — ровно те версии, что в нём; без него — по package.json
    cmd = 'ci' if os.path.exists(os.path.join(stage, 'package-lock.json')) else 'install'
    print(f'== npm {cmd} --omit=dev')
    subprocess.run(['npm', cmd, '--omit=dev', '--ignore-scripts', '--no-audit', '--no-fund'],
                   cwd=stage, check=True, shell=(os.name == 'nt'))
    os.makedirs(SERVER_DIR, exist_ok=True)
    with zipfile.ZipFile(SERVER_ZIP, 'w', zipfile.ZIP_DEFLATED) as z:
        for base, _, files in sorted(os.walk(top)):
            for f in sorted(files):
                full = os.path.join(base, f)
                z.write(full, os.path.relpath(full, top).replace(os.sep, '/'))
    data = open(SERVER_ZIP, 'rb').read()
    info = {
        'version': version,
        'sha256': hashlib.sha256(data).hexdigest(),
        'size': len(data),
        'built': datetime.date.today().isoformat(),
    }
    with open(os.path.join(SERVER_DIR, 'version.json'), 'w', encoding='utf-8') as f:
        json.dump(info, f, ensure_ascii=False, indent=2)
        f.write('\n')
    print(f'== server/TorrStream-android-server.zip: {len(data) // 1024} КБ, {info["version"]}')


def bundle_rust(top, src, dist):
    """Сборки сервера 2.x и запуск. Версию приложение читает из первой строки server.js"""
    config = open(os.path.join(src, 'rust', 'app', 'src', 'config.rs'), encoding='utf-8').read()
    version = re.search(r'pub const VERSION: &str = "([^"]+)"', config).group(1)
    for cpu, name in RUST.items():
        os.makedirs(os.path.join(top, 'rust', cpu))
        shutil.copyfile(os.path.join(dist, name), os.path.join(top, 'rust', cpu, 'torrstream'))
    shutil.copy2(os.path.join(src, 'THIRD-PARTY-LICENSES.txt'), top)
    launcher = open(os.path.join(ROOT, 'tools', 'launcher.js'), encoding='utf-8').read()
    with open(os.path.join(top, 'server.js'), 'w', encoding='utf-8', newline='\n') as f:
        f.write(f"// '{version}'\n" + launcher)
    return version


def minify_server(stage):
    """
    Свой код сервера — в минифицированном виде (esbuild): без комментариев, локальные
    имена сокращены, архив меньше. Раскладка файлов та же — пути воркеров, require и __dirname не меняются;
    node_modules (открытые библиотеки) не трогаем.
    """
    files = [os.path.relpath(os.path.join(base, f), stage)
             for base, _, names in os.walk(stage) for f in names if f.endswith('.js')]
    print(f'== esbuild --minify: {len(files)} файлов')
    subprocess.run(['npx', '-y', f'esbuild@{ESBUILD_VERSION}', *files,
                    '--minify', '--format=cjs', '--platform=node', '--target=node20',
                    '--legal-comments=none', '--charset=utf8', '--log-level=warning',
                    '--outdir=.', '--outbase=.', '--allow-overwrite'],
                   cwd=stage, check=True, shell=(os.name == 'nt'))


def copy_server_to_assets():
    if not os.path.isfile(SERVER_ZIP):
        sys.exit('нет server/TorrStream-android-server.zip — запустите с --server-src')
    os.makedirs(ASSETS, exist_ok=True)
    shutil.copyfile(SERVER_ZIP, os.path.join(ASSETS, 'server.zip'))


def fetch_ffmpeg(tag, abi, token):
    """ffmpeg-<abi> и ffprobe-<abi> из релиза <tag> этого репозитория (токен — на случай закрытого)"""
    rel = json.loads(github_get(f'https://api.github.com/repos/{REPO}/releases/tags/{tag}', token))
    assets = {a['name']: a['url'] for a in rel.get('assets', [])}
    for name in ('ffmpeg', 'ffprobe'):
        asset = f'{name}-{abi}'
        if asset not in assets:
            sys.exit(f'в релизе {tag} нет {asset}')
        print(f'== {asset} из {tag}')
        with open(os.path.join(JNI, abi, f'lib{name}.so'), 'wb') as f:
            f.write(github_get(assets[asset], token, binary=True))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--server-src', help='собрать server/ заново из исходников сервера TorrStream')
    ap.add_argument('--rust-dist', help='папка со сборками TorrStream-android-* (нужна с --server-src)')
    ap.add_argument('--no-ffmpeg', action='store_true', help='только server/, без ffmpeg для APK')
    ap.add_argument('--abi', choices=ABIS, action='append', help='только эти ABI (по умолчанию все)')
    ap.add_argument('--ffmpeg-tag', default='ffmpeg-8.0', help='релиз с ffmpeg (workflow ffmpeg.yml)')
    args = ap.parse_args()
    os.makedirs(WORK, exist_ok=True)
    if args.server_src:
        if not args.rust_dist:
            sys.exit('вместе с --server-src нужен --rust-dist')
        bundle_server(args.server_src, args.rust_dist)
    copy_server_to_assets()
    if args.no_ffmpeg:
        return
    token = github_token()
    for abi in args.abi or ABIS:
        os.makedirs(os.path.join(JNI, abi), exist_ok=True)
        # Прежняя сборка сервера через pkg (musl) — на Android не запускается
        old = os.path.join(JNI, abi, 'libtorrstream.so')
        if os.path.exists(old):
            os.remove(old)
        fetch_ffmpeg(args.ffmpeg_tag, abi, token)


if __name__ == '__main__':
    main()
