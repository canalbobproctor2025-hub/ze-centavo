"""Copia o IG_TOKEN do .env para a área de transferência. O usuário executa (COPIAR-TOKEN.cmd)."""
import subprocess
import sys

from postar_ig import ler_env

token = ler_env().get("IG_TOKEN", "")
if not token.startswith("EA"):
    sys.exit("ERRO: o IG_TOKEN não está preenchido no .env.")
if "--testar" in sys.argv:
    sys.exit("ok")
subprocess.run(["clip"], input=token, text=True, check=True)
print("TOKEN COPIADO.\n")
print("Agora, na aba do GitHub que está aberta no navegador do app:")
print("  1. Clique no campo Secret e aperte CTRL+V")
print("  2. Clique no botão verde Add secret\n")
print("Se a aba foi fechada, abra:")
print("https://github.com/canalbobproctor2025-hub/ze-centavo/settings/secrets/actions/new  (Name: IG_TOKEN)")
