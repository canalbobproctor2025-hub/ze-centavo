"""Relógio da postagem na nuvem (GitHub Actions, repositório público = minutos grátis).

O agendamento do GitHub atrasa horas ou pula disparos. Este script fica acordado dentro de uma
execução do Actions e posta na hora exata (variável HORARIOS, padrão 8h, 11h30, 14h, 18h, 21h de Brasília):
  1. ao começar, roda `postar_ig.py agendado` (recupera algum horário perdido);
  2. dorme até o próximo horário e roda `agendado` de novo, salvando o registro no repositório
     (se estiver atrasado, confere de novo a cada 15 min até recuperar);
  3. perto do limite de 6 h do GitHub, aciona uma nova execução de si mesmo e termina.
Um disparo agendado de hora em hora (relogio.yml) religa o relógio se ele parar por algum motivo.
"""
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from postar_ig import HORARIOS  # noqa: E402

RAIZ = Path(__file__).resolve().parent.parent
LIMITE_S = 5 * 3600 + 30 * 60  # o GitHub mata a execução em 6 h; passa o bastão antes
INICIO = time.time()


def log(msg):
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


def sh(*cmd, ok=False):
    r = subprocess.run(cmd, cwd=RAIZ)
    if r.returncode and not ok:
        log(f"falhou ({r.returncode}): {' '.join(cmd)}")
    return r.returncode


def rodada():
    """Roda `agendado`; devolve True se ficou algum horário de hoje sem post."""
    sh("git", "pull", "-q", "--rebase")
    r = subprocess.run([sys.executable, "scripts/postar_ig.py", "agendado"], cwd=RAIZ,
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    print(r.stdout + r.stderr, end="", flush=True)
    sh("git", "add", "postagem/postados.json", "postagem/log.txt")
    if sh("git", "diff", "--cached", "--quiet", ok=True):
        sh("git", "commit", "-qm", f"postagem: registro {datetime.now():%d/%m %H:%M}")
        for _ in range(3):
            sh("git", "pull", "-q", "--rebase")
            if sh("git", "push", "-q") == 0:
                break
            time.sleep(10)
    return "Em dia" not in r.stdout


def proximo_horario(agora):
    for dia in (0, 1):
        for h in HORARIOS:
            hh, mm = map(int, h.split(":"))
            t = (agora + timedelta(days=dia)).replace(hour=hh, minute=mm, second=5, microsecond=0)
            if t > agora:
                return t


def main():
    log(f"Relógio ligado. Horários: {', '.join(HORARIOS)}")
    atrasado = rodada()
    while True:
        alvo = proximo_horario(datetime.now())
        if atrasado:
            alvo = min(alvo, datetime.now() + timedelta(minutes=15))
        espera = (alvo - datetime.now()).total_seconds()
        if time.time() + espera > INICIO + LIMITE_S:
            # dorme até o limite ANTES de religar (religar na hora criava execuções em cascata à noite)
            resto = max(0, INICIO + LIMITE_S - time.time())
            log(f"Próximo horário ({alvo:%d/%m %H:%M}) passa do limite: durmo {resto / 60:.0f} min e passo o bastão.")
            time.sleep(resto)
            sh("gh", "workflow", "run", "relogio.yml")
            return
        log(f"Esperando até {alvo:%d/%m %H:%M} ({espera / 60:.0f} min).")
        time.sleep(max(0, espera))
        atrasado = rodada()


if __name__ == "__main__":
    main()
