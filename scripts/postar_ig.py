"""Postagem automática de Reels no Instagram, rodando na nuvem (GitHub Actions) — modelo da skill /instagram-nuvem.

Fila (o projeto coloca os arquivos aqui, em ordem):
  postagem/fila/<lote>/NN-nome.mp4   vídeo vertical 1080x1920
  postagem/fila/<lote>/NN-nome.txt   legenda (até 2200 caracteres)
  postagem/fila/<lote>/NN-nome.png   capa 1080x1920 (opcional; entra como cartão final de 0,6 s)

Comandos:
  python scripts/postar_ig.py configurar [usuario_ig]  # token do Explorer → token da Página que não expira + IG_USER_ID
  python scripts/postar_ig.py verificar                # testa conta e token (não posta)
  python scripts/postar_ig.py status                   # fila e publicados
  python scripts/postar_ig.py simular                  # mostra o próximo post (não posta)
  python scripts/postar_ig.py nuvem                    # prepara (capa + ≤25 MB) e sobe a fila no Release do GitHub
  python scripts/postar_ig.py postar                   # posta o próximo agora
  python scripts/postar_ig.py agendado                 # posta se o horário atual ainda não teve post (cron)

.env (só no PC, nunca no git): FB_APP_ID, FB_APP_SECRET, IG_TOKEN, IG_USER_ID, IG_MODO=facebook.
Na nuvem (IG_NUVEM=1): IG_TOKEN e IG_USER_ID vêm dos segredos; a fila vem de postagem/nuvem.json e os vídeos do
Release <lote>. Registro: postagem/postados.json e postagem/log.txt (o robô faz commit deles).
"""
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import requests

for _f in (sys.stdout, sys.stderr):  # Windows: evita erro ao imprimir acentos e símbolos
    try:
        _f.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass

RAIZ = Path(__file__).resolve().parent.parent
VERSAO = "v27.0"
PASTA = RAIZ / "postagem"
FILA = PASTA / "fila"
ENVIO = PASTA / "envio"
REGISTRO = PASTA / "postados.json"
MANIFESTO = PASTA / "nuvem.json"
LOG = PASTA / "log.txt"
TIMEOUT = 60
LIMITE_UPLOAD = 25 * 1024 * 1024  # o rupload recusa arquivos grandes ("ProcessingFailedError")
CAPA_S = 0.6
NUVEM = os.environ.get("IG_NUVEM") == "1"
SEM_JANELA = getattr(subprocess, "CREATE_NO_WINDOW", 0)


# ------------------------------------------------------------------ utilidades
def limpar_segredo(k, v):
    """Segredos colados no GitHub costumam vir com espaços, quebras de linha ou 'IG_TOKEN=' junto."""
    padrao = {"IG_TOKEN": r"EA[A-Za-z0-9]{40,}", "IG_USER_ID": r"\d{5,}"}.get(k)
    m = re.search(padrao, v) if padrao else None
    return m.group(0) if m else v.strip()


def ler_env():
    env = {}
    arq = RAIZ / ".env"
    if arq.exists():
        for linha in arq.read_text(encoding="utf-8").splitlines():
            linha = linha.strip()
            if linha and not linha.startswith("#") and "=" in linha:
                k, v = linha.split("=", 1)
                env[k.strip()] = v.strip()
    for k in ("IG_MODO", "IG_USER_ID", "IG_TOKEN"):
        if os.environ.get(k, "").strip() and not env.get(k):
            env[k] = limpar_segredo(k, os.environ[k])
    return env


def gravar_env(novos):
    arq = RAIZ / ".env"
    linhas = arq.read_text(encoding="utf-8").splitlines() if arq.exists() else []
    feitos = set()
    for i, l in enumerate(linhas):
        k = l.split("=", 1)[0].strip()
        if k in novos:
            linhas[i] = f"{k}={novos[k]}"
            feitos.add(k)
    linhas += [f"{k}={v}" for k, v in novos.items() if k not in feitos]
    arq.write_text("\n".join(linhas) + "\n", encoding="utf-8")


def log(msg):
    PASTA.mkdir(exist_ok=True)
    linha = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(linha)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(linha + "\n")


def ler_json(arq):
    return json.loads(arq.read_text(encoding="utf-8")) if arq.exists() else {}


def salvar_json(arq, dados):
    arq.parent.mkdir(parents=True, exist_ok=True)
    tmp = arq.with_suffix(".tmp")
    tmp.write_text(json.dumps(dados, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(arq)


def fila():
    """[(chave, mp4, legenda, capa|None)] na ordem de postagem."""
    if NUVEM:
        man = ler_json(MANIFESTO)
        return [(c, ENVIO / f"{c}.mp4", man[c]["legenda"], None) for c in sorted(man)]
    itens = []
    for mp4 in sorted(FILA.glob("*/[0-9][0-9]*.mp4")):
        txt, png = mp4.with_suffix(".txt"), mp4.with_suffix(".png")
        if txt.exists():
            itens.append((f"{mp4.parent.name}/{mp4.stem}", mp4, txt.read_text(encoding="utf-8").strip(),
                          png if png.exists() else None))
    return itens


def pendentes(reg):
    return [i for i in fila() if reg.get(i[0], {}).get("status") != "publicado"]


def duracao(mp4):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(mp4)],
                       capture_output=True, text=True, check=True, creationflags=SEM_JANELA)
    return float(r.stdout.strip())


def preparar(chave, mp4, capa):
    """Arquivo final para upload (capa no fim, ≤25 MB, yuv420p) + thumb_offset em ms (ou None sem capa)."""
    if NUVEM:
        if not mp4.exists():
            mp4.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["gh", "release", "download", chave.split("/")[0], "-p", mp4.name,
                            "-D", str(mp4.parent), "--clobber"], cwd=RAIZ, check=True)
        return mp4, ler_json(MANIFESTO)[chave].get("thumb_ms")
    dur = duracao(mp4)
    thumb = int((dur + CAPA_S / 2) * 1000) if capa else None
    destino = ENVIO / f"{chave}.mp4"
    fontes = [mp4] + ([capa] if capa else [])
    if destino.exists() and destino.stat().st_mtime >= max(f.stat().st_mtime for f in fontes):
        return destino, thumb
    destino.parent.mkdir(parents=True, exist_ok=True)
    tmp = destino.with_name(destino.stem + ".tmp.mp4")  # nunca escrever no arquivo que outro processo usa
    cod = ["-c:v", "libx264", "-preset", "medium", "-crf", "21", "-maxrate", "4500k", "-bufsize", "9000k",
           "-pix_fmt", "yuv420p", "-profile:v", "high", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart"]
    if capa:
        cmd = ["ffmpeg", "-v", "error", "-y", "-i", str(mp4),
               "-loop", "1", "-framerate", "30", "-t", str(CAPA_S), "-i", str(capa),
               "-f", "lavfi", "-t", str(CAPA_S), "-i", "anullsrc=r=48000:cl=stereo",
               "-filter_complex",
               "[0:v]fps=30,scale=1080:1920,setsar=1,format=yuv420p[v0];"
               "[1:v]scale=1080:1920,setsar=1,format=yuv420p[v1];"
               "[0:a]aformat=sample_rates=48000:channel_layouts=stereo[a0];"
               "[v0][a0][v1][2:a]concat=n=2:v=1:a=1[v][a]",
               "-map", "[v]", "-map", "[a]", *cod, str(tmp)]
    else:
        cmd = ["ffmpeg", "-v", "error", "-y", "-i", str(mp4), "-vf", "scale=1080:1920,setsar=1", *cod, str(tmp)]
    subprocess.run(cmd, check=True, creationflags=SEM_JANELA)
    if tmp.stat().st_size > LIMITE_UPLOAD:
        tmp.unlink()
        raise RuntimeError(f"{chave}: mesmo comprimido passou de 25 MB (vídeo longo demais?)")
    tmp.replace(destino)
    return destino, thumb


def erro_api(r):
    try:
        e = r.json().get("error", {})
        if not e:  # o rupload responde em outro formato (debug_info)
            return f"HTTP {r.status_code}: {r.text[:400]}"
        return f"HTTP {r.status_code}: {e.get('message')} (code {e.get('code')}, subcode {e.get('error_subcode')})"
    except Exception:
        return f"HTTP {r.status_code}: {r.text[:300]}"


class Api:
    def __init__(self, env):
        self.ig, self.token = env.get("IG_USER_ID", ""), env.get("IG_TOKEN", "")
        if not self.ig or not self.token:
            raise RuntimeError("Falta IG_USER_ID e/ou IG_TOKEN (.env no PC, segredos no GitHub).")
        self.base = f"https://graph.facebook.com/{VERSAO}"

    def _req(self, metodo, caminho, **kw):
        r = requests.request(metodo, f"{self.base}/{caminho}", headers={"Authorization": f"Bearer {self.token}"},
                             timeout=TIMEOUT, **kw)
        if not r.ok:
            raise RuntimeError(erro_api(r))
        return r.json()

    def get(self, caminho, **params):
        return self._req("GET", caminho, params=params)

    def post(self, caminho, **dados):
        return self._req("POST", caminho, data=dados)

    def criar_container(self, arq, legenda, thumb_ms):
        extra = {"thumb_offset": str(thumb_ms)} if thumb_ms else {}
        resp = self.post(f"{self.ig}/media", media_type="REELS", upload_type="resumable",
                         caption=legenda, share_to_feed="true", **extra)
        conteudo = arq.read_bytes()  # bytes inteiros: enviado como fluxo o rupload dá ProcessingFailedError
        r = requests.post(resp["uri"], data=conteudo, timeout=600, headers={
            "Authorization": f"OAuth {self.token}", "offset": "0", "file_size": str(len(conteudo))})
        if not r.ok:
            raise RuntimeError("upload do vídeo falhou: " + erro_api(r))
        return resp["id"]

    def criar_container_link(self, url, legenda, thumb_ms):
        """O Instagram busca o vídeo no Release público (o rupload recusa alguns vídeos com ProcessingFailedError)."""
        extra = {"thumb_offset": str(thumb_ms)} if thumb_ms else {}
        return self.post(f"{self.ig}/media", media_type="REELS", video_url=url, caption=legenda,
                         share_to_feed="true", **extra)["id"]

    def esperar(self, container, limite_s=900):
        inicio = time.time()
        while time.time() - inicio < limite_s:
            st = self.get(container, fields="status_code,status")
            if st.get("status_code") == "FINISHED":
                return
            if st.get("status_code") in ("ERROR", "EXPIRED"):
                raise RuntimeError(f"o Instagram recusou o vídeo: {st.get('status')}")
            time.sleep(20)
        raise RuntimeError("o Instagram demorou demais para processar o vídeo")

    def publicar(self, container):
        return self.post(f"{self.ig}/media_publish", creation_id=container)["id"]

    def link(self, media_id):
        try:
            return self.get(media_id, fields="permalink").get("permalink", "")
        except RuntimeError:
            return ""

    def cota(self):
        d = self.get(f"{self.ig}/content_publishing_limit", fields="quota_usage,config")["data"][0]
        return d.get("quota_usage", 0), d.get("config", {}).get("quota_total", 50)


# ------------------------------------------------------------------ comandos
def configurar():
    env = ler_env()
    token = env.get("IG_TOKEN")
    if not token:
        sys.exit("Cole o token do Graph API Explorer em .env como IG_TOKEN=... e rode de novo.")
    base = f"https://graph.facebook.com/{VERSAO}"
    if not (env.get("FB_APP_ID") and env.get("FB_APP_SECRET")):
        sys.exit("Preencha FB_APP_ID e FB_APP_SECRET no .env (sem eles o token expira em ~1 hora).")
    r = requests.get(f"{base}/oauth/access_token", timeout=TIMEOUT, params={
        "grant_type": "fb_exchange_token", "client_id": env["FB_APP_ID"],
        "client_secret": env["FB_APP_SECRET"], "fb_exchange_token": token})
    if not r.ok:
        sys.exit("Não consegui gerar o token de longa duração: " + erro_api(r))
    token = r.json()["access_token"]
    r = requests.get(f"{base}/me/accounts", timeout=TIMEOUT, headers={"Authorization": f"Bearer {token}"},
                     params={"fields": "name,access_token,instagram_business_account{username}"})
    if not r.ok:
        sys.exit("Não consegui listar as Páginas: " + erro_api(r))
    paginas = [p for p in r.json().get("data", []) if p.get("instagram_business_account")]
    if not paginas:
        sys.exit("Nenhuma Página do Facebook com Instagram profissional ligado foi autorizada neste token.")
    quero = sys.argv[2].lstrip("@") if len(sys.argv) > 2 else None
    alvo = next((p for p in paginas if p["instagram_business_account"].get("username") == quero), None)
    if quero and not alvo:
        sys.exit(f"@{quero} não está entre as contas autorizadas: "
                 + ", ".join("@" + p["instagram_business_account"].get("username", "?") for p in paginas))
    if not alvo:
        if len(paginas) > 1:
            sys.exit("Mais de uma conta autorizada; rode: python scripts/postar_ig.py configurar <usuario_ig>")
        alvo = paginas[0]
    gravar_env({"IG_MODO": "facebook", "IG_USER_ID": alvo["instagram_business_account"]["id"],
                "IG_TOKEN": alvo["access_token"]})
    print(f"Configurado: Página '{alvo['name']}' → @{alvo['instagram_business_account'].get('username')}. "
          "Token da Página (não expira) salvo no .env.")


def verificar():
    api = Api(ler_env())
    conta = api.get(api.ig, fields="username,followers_count,media_count")
    usado, total = api.cota()
    print(f"Conta OK: @{conta.get('username')} | seguidores {conta.get('followers_count')} | posts {conta.get('media_count')}")
    print(f"Token com {len(api.token)} caracteres | cota nas últimas 24h: {usado}/{total}")


def status():
    reg = ler_json(REGISTRO)
    todos, pend = fila(), pendentes(reg)
    print(f"Na fila: {len(pend)} | publicados: {len(todos) - len(pend)} | ≈ {len(pend) / 5:.0f} dias a 5 por dia")
    for chave, *_ in pend[:5]:
        extra = reg.get(chave, {}).get("status")
        print(f"  próximo: {chave}" + (f"  [{extra}]" if extra else ""))


def simular():
    pend = pendentes(ler_json(REGISTRO))
    if not pend:
        return print("Fila vazia.")
    chave, mp4, legenda, capa = pend[0]
    arq, thumb = preparar(chave, mp4, capa)
    print(f"Postaria agora: {chave} ({arq.stat().st_size / 1e6:.1f} MB, capa: {'sim' if thumb else 'não'})\n"
          f"--- legenda ---\n{legenda}")


def nuvem():
    man = ler_json(MANIFESTO)
    pend = pendentes(ler_json(REGISTRO))
    for lote in sorted({c.split("/")[0] for c, *_ in pend}):
        if subprocess.run(["gh", "release", "view", lote], cwd=RAIZ, capture_output=True).returncode != 0:
            subprocess.run(["gh", "release", "create", lote, "--title", f"Vídeos {lote}",
                            "--notes", "Reels prontos para a postagem automática."], cwd=RAIZ, check=True)
    for i, (chave, mp4, legenda, capa) in enumerate(pend, 1):
        if chave not in man:
            arq, thumb = preparar(chave, mp4, capa)
            subprocess.run(["gh", "release", "upload", chave.split("/")[0], str(arq), "--clobber"], cwd=RAIZ, check=True)
            man[chave] = {"thumb_ms": thumb, "legenda": legenda}
            salvar_json(MANIFESTO, man)
        print(f"[{i}/{len(pend)}] {chave} na nuvem")
    print("Pronto. Agora: git add -A && git commit -m 'fila' && git push")


HORARIOS = os.environ.get("HORARIOS", "08:00,11:30,14:00,18:00,21:00").split(",")  # Brasília (TZ do workflow)


def agendado():
    """Chamado pelos disparos agendados. O GitHub atrasa ou pula disparos, então o robô recupera:
    posta se hoje saíram menos posts do que horários já passados, com no mínimo 50 min entre posts."""
    agora = datetime.now()
    hoje = agora.strftime("%Y-%m-%d")
    # COMECA_EM (ex.: 2026-12-18T18:00): horários e posts anteriores não contam, para não "recuperar" o que nunca foi agendado
    comeca = os.environ.get("COMECA_EM", "")
    devidos = sum(1 for h in HORARIOS if agora.strftime("%H:%M") >= h and f"{hoje}T{h}" >= comeca)
    datas = sorted(v["publicado_em"] for v in ler_json(REGISTRO).values() if v.get("publicado_em"))
    feitos = sum(1 for d in datas if d.startswith(hoje) and d >= comeca)
    if feitos >= devidos:
        return print(f"Em dia: {feitos} post(s) hoje para {devidos} horário(s) já passados.")
    if datas and (agora - datetime.fromisoformat(datas[-1])).total_seconds() < 50 * 60:
        return print("Último post há menos de 50 min: espero o próximo disparo.")
    print(f"Atrasado: {feitos} post(s) hoje para {devidos} horário(s). Postando.")
    postar()


def postar():
    reg = ler_json(REGISTRO)
    pend = pendentes(reg)
    if not pend:
        return log("Fila vazia: nada para postar.")
    chave, mp4, legenda, capa = pend[0]
    try:
        api = Api(ler_env())
    except RuntimeError as e:
        log(f"Não postei {chave}: {e}")
        sys.exit(1)
    item = reg.get(chave, {})
    try:
        usado, total = api.cota()
        if usado >= total:
            return log(f"Cota do Instagram cheia ({usado}/{total}); tento no próximo horário.")
        container = item.get("container")
        if not container or time.time() - item.get("container_em", 0) > 20 * 3600:
            log(f"{chave}: enviando vídeo...")
            repo = os.environ.get("GITHUB_REPOSITORY")
            if NUVEM and repo:
                url = f"https://github.com/{repo}/releases/download/{chave.split('/')[0]}/{mp4.name}"
                container = api.criar_container_link(url, legenda, ler_json(MANIFESTO)[chave].get("thumb_ms"))
            else:
                arq, thumb = preparar(chave, mp4, capa)
                container = api.criar_container(arq, legenda, thumb)
            item.update(status="enviado", container=container, container_em=time.time())
            reg[chave] = item
            salvar_json(REGISTRO, reg)
        api.esperar(container)
        media_id = api.publicar(container)
        item.update(status="publicado", media_id=media_id, link=api.link(media_id),
                    publicado_em=datetime.now().isoformat(timespec="seconds"))
        item.pop("erro", None)
        reg[chave] = item
        salvar_json(REGISTRO, reg)
        log(f"{chave}: PUBLICADO {item['link']}")
    except Exception as e:  # noqa: BLE001
        item.pop("container", None)  # container recusado não serve para a próxima tentativa
        item.update(status="falhou", erro=str(e)[:500], tentativas=item.get("tentativas", 0) + 1)
        reg[chave] = item
        salvar_json(REGISTRO, reg)
        log(f"{chave}: FALHOU ({e}). Fica no topo da fila para o próximo horário.")
        sys.exit(1)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    acoes = {"configurar": configurar, "verificar": verificar, "status": status,
             "simular": simular, "nuvem": nuvem, "postar": postar, "agendado": agendado}
    if cmd not in acoes:
        sys.exit(__doc__)
    try:
        acoes[cmd]()
    except RuntimeError as e:
        sys.exit(str(e))
