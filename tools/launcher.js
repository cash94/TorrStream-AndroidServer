// Запуск сервера на Android: приложение зовёт «node server.js», а сервер 2.x —
// отдельная программа (rust/<процессор>). Не запустилась на этом устройстве —
// работает сервер на Node из папки node/, база у них общая.
const { spawn } = require('child_process');
const fs = require('fs');
const path = require('path');

const SOON_MS = 20 * 1000;
const cpu = { arm64: 'arm64', arm: 'armv7', x64: 'x64' }[process.arch];
const bin = path.join(__dirname, 'rust', String(cpu), 'torrstream');
const pidFile = path.join(process.env.TORRSTREAM_HOME || __dirname, 'rust.pid');

let child = null;
let stopping = false;

function onNode(why) {
    console.log(`⚠️ Сервер 2.x здесь не запустился (${why}) — включаю сервер на Node`);
    process.removeAllListeners('SIGTERM');
    process.removeAllListeners('SIGINT');
    require('./node/server.js');
}

// Приложение убили вместе с нами, а сервер остался и держит порт
function stopStale() {
    try {
        const pid = Number(fs.readFileSync(pidFile, 'utf8'));
        if (pid > 1 && fs.readFileSync(`/proc/${pid}/cmdline`, 'utf8').includes(bin)) process.kill(pid, 'SIGKILL');
    } catch (e) { /* не осталось */ }
}

function stop() {
    if (stopping) return;
    stopping = true;
    if (!child) process.exit(0);
    child.kill('SIGTERM');
    setTimeout(() => child.kill('SIGKILL'), 3000);
}

function start() {
    if (!cpu || !fs.existsSync(bin)) return onNode(`нет сборки для ${process.arch}`);
    stopStale();
    const env = Object.assign({}, process.env, { TORRSTREAM_ANDROID: '1' });
    // Это для Node из Termux: системные библиотеки серверу 2.x нужны свои
    ['LD_LIBRARY_PATH', 'LD_PRELOAD', 'OPENSSL_CONF', 'SSL_CERT_DIR'].forEach((k) => delete env[k]);
    process.on('SIGTERM', stop);
    process.on('SIGINT', stop);
    const at = Date.now();
    let failed = false;
    const fail = (why) => { if (failed) return; failed = true; child = null; onNode(why); };
    try {
        fs.chmodSync(bin, 0o755);
        // Вывод — через нас, а не напрямую: убьют Node, и приложение заметит обрыв
        child = spawn(bin, process.argv.slice(2), { env, stdio: ['ignore', 'pipe', 'pipe'] });
        child.stdout.pipe(process.stdout);
        child.stderr.pipe(process.stderr);
    } catch (e) { return fail(e.message); }
    child.on('error', (e) => fail(e.message));
    child.on('exit', (code, signal) => {
        if (stopping) process.exit(0);
        if (Date.now() - at < SOON_MS && code !== 0) return fail(signal || `код ${code}`);
        process.exit(code === null ? 1 : code);
    });
    if (child.pid) try { fs.writeFileSync(pidFile, String(child.pid)); } catch (e) { /* не страшно */ }
}

start();
