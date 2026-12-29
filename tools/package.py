"""Build and validate a single, self-contained Windows x64 executable."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT/'build'
CACHE = BUILD/'cache'
URLS = {
    'python.zip': ('https://www.python.org/ftp/python/3.14.5/python-3.14.5-embed-amd64.zip',
                   'ba6bd811c4eedb19195cf275770ef127e893d63701e24152606e2cb76f6d876a'),
}
WHEELS = {
    'capstone-5.0.9-py3-none-win_amd64.whl': '732cedbbb56d42e723f14d7af6387f1454194a820b4b96b56d1e53f865ef85d0',
    'numpy-2.5.3-cp314-cp314-win_amd64.whl': '2c25dfa72943e4336ddb6b0ee4277b47a0c85bede0807530ec68103bf58e2c10',
}
SOURCES = ('bot chop_speed desktop_bridge enemy_sensor forest_mem hotkey_catalog input_ctl main '
           'mem navigation overlay telemetry threats').split()
NAME = 'ForestFarm.exe'


def run(*args, **kw):
    subprocess.run(args, check=True, **kw)


def sha(path):
    with open(path, 'rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def verify(path, expected):
    if sha(path) != expected:
        raise RuntimeError(f'Unexpected SHA-256 for {path}')


def dependencies():
    CACHE.mkdir(parents=True, exist_ok=True)
    for name,(url,digest) in URLS.items():
        dest = CACHE/name
        if not dest.is_file():
            download = dest.with_suffix('.part')
            run('curl.exe','--retry','2','-fSL',url,'-o',download)
            verify(download,digest)
            download.replace(dest)
        verify(dest,digest)
    if not all((CACHE/f).is_file() for f in WHEELS):
        run(sys.executable,'-m','pip','download','--only-binary=:all:','--no-deps',
            '--platform','win_amd64','--python-version','3.14','--implementation','cp','--abi','cp314',
            'capstone==5.0.9','numpy==2.5.3','--dest',CACHE)
    for name,digest in WHEELS.items():
        verify(CACHE/name,digest)


def compile_app():
    run('powershell.exe','-NoProfile','-File',ROOT/'tools/make-icon.ps1',cwd=ROOT)
    run('dotnet','restore','desktop/ForestFarm.csproj','--locked-mode',cwd=ROOT)
    run('npm.cmd','ci','--prefer-offline','--no-audit','--no-fund',cwd=ROOT/'ui')
    run('npm.cmd','run','build',cwd=ROOT/'ui',env={**os.environ,'FOREST_BUILD_PYTHON':sys.executable})


def stage(app):
    """Include just the app, its locked dependencies and licenses."""
    worker = app/'worker'
    python = app/'python'
    worker.mkdir(parents=True)
    for module in SOURCES:
        shutil.copyfile(ROOT/(module+'.py'),worker/(module+'.py'))
    ui = ROOT/'ui/dist'
    (app/'ui').mkdir()
    for name in ('app.css', 'app.js', 'index.html', 'licenses.txt'):
        shutil.copyfile(ui/name, app/'ui'/name)
    css = (ui/'app.css').read_text(encoding='utf-8')
    fonts = [p for p in ui.glob('*.woff2') if p.name in css]
    if not fonts or len(fonts) != css.count('.woff2'):
        raise RuntimeError('Missing UI fonts')
    for font in fonts:
        shutil.copyfile(font, app/'ui'/font.name)
    for file in ('python.zip',*WHEELS):
        with zipfile.ZipFile(CACHE/file) as z:
            # Keep NumPy's runtime (including numpy.testing), native modules,
            # metadata and licenses. Its own test suites are not run by the app.
            z.extractall(python, members=[f for f in z.infolist()
                if not (f.filename.startswith('numpy/') and '/tests/' in f.filename)])
    (python/'python314._pth').write_text('python314.zip\n.\n../worker\n',encoding='ascii')
    licenses = app/'licenses'
    licenses.mkdir()
    nuget = Path(os.environ.get('NUGET_PACKAGES',Path.home()/'.nuget/packages'))
    for package,version,files in [
        ('microsoft.netcore.app.runtime.win-x64','10.0.9',['LICENSE.TXT','THIRD-PARTY-NOTICES.TXT']),
        ('microsoft.windowsdesktop.app.runtime.win-x64','10.0.9',['LICENSE']),
        ('microsoft.web.webview2','1.0.4402.50',['LICENSE.txt','NOTICE.txt'])]:
        for file in files:
            shutil.copyfile(nuget/package/version/file, licenses/(package+'-'+file))


def smoke(exe, cache, name):
    """Launch the bundled runtime without using a developer installation."""
    log = BUILD/(name+'.log')
    args = [exe, '--self-test', '--log-file', log]
    env = {k:v for k,v in os.environ.items()
           if not k.upper().startswith(('DOTNET_', 'PYTHON', 'WEBVIEW2_'))}
    windows = os.environ['SYSTEMROOT']
    env['PATH'] = windows+r'\System32;'+windows
    env['DOTNET_BUNDLE_EXTRACT_BASE_DIR'] = str(cache)
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = subprocess.SW_HIDE
    print('Checking', name, flush=True)
    run(*args, cwd=exe.parent, env=env, timeout=2000, startupinfo=startup)
    if 'SELF-TEST PASS' not in log.read_text(encoding='utf-8').split('Forest Farm self-test')[-1]:
        raise RuntimeError(f'See {log}')


def contents(folder):
    return {p.relative_to(folder):sha(p) for p in folder.rglob('*') if p.is_file()}


def main():
    dependencies()
    compile_app()
    with tempfile.TemporaryDirectory(dir=BUILD, prefix='bundle-') as tmp:
        work = Path(tmp).resolve()
        if work.parent != BUILD.resolve():
            raise RuntimeError('Unexpected staging directory')
        app, out, cache = work/'app', work/'publish', work/'runtime'
        stage(app)
        run('dotnet', 'publish', 'desktop/ForestFarm.csproj', '--no-restore',
            '-c', 'Release', '-o', out, '-p:PortablePayload='+str(app), cwd=ROOT)
        exe = out/NAME
        if list(out.iterdir()) != [exe] or not exe.is_file():
            raise RuntimeError('Expected exactly one executable')
        smoke(exe, cache, 'first-launch')
        extracted, = cache.glob('*/*/app')
        if contents(app) != contents(extracted):
            raise RuntimeError('The embedded application differs from the staged files')
        smoke(exe, cache, 'second-launch')
        if list(out.iterdir()) != [exe]:
            raise RuntimeError('Launch created files alongside the executable')
        dest = ROOT/NAME
        exe.replace(dest)
    print(dest, dest.stat().st_size, sha(dest), flush=True)


if __name__ == '__main__':
    main()
