import ctypes
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import winreg

from config.settings import carregar_settings, settings
from main import run_agent
from src.ai.learner import (
    aprovar_despacho_para_matriz,
    descartar_despacho_aprovacao,
    executar_aprendizado_setores,
    listar_despachos_pendentes_aprovacao,
)
from src.utils.logger import get_logger
from src.utils.ollama_client import (
    baixar_modelo_ollama,
    garantir_ollama_ativo,
    listar_modelos_ollama,
)
from src.utils.user_profile import (
    carregar_config_usuario,
    carregar_credenciais_seguras,
    obter_pasta_recurso,
    perfil_usuario_configurado,
    salvar_config_usuario,
    salvar_credenciais_seguras,
)

logger = get_logger(__name__)

APP_NAME = "AgenteProtocolo"
if os.name == "nt":
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("SESP.CTIC.AgenteProtocolo")
    except Exception:
        pass
REG_RUN_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
TASK_24H_NAME = "AgenteProtocolo_Lembrete24h"
INTERVALO_INATIVIDADE_HORAS = 24


def obter_pasta_dados_app() -> Path:
    base = os.getenv("APPDATA") or str(Path.home())
    pasta = Path(base) / APP_NAME
    pasta.mkdir(parents=True, exist_ok=True)
    return pasta


def arquivo_ultimo_uso() -> Path:
    return obter_pasta_dados_app() / "ultimo_uso.json"


def registrar_uso_agora(motivo: str = "execucao") -> None:
    """Salva o timestamp atual como última atividade do usuário no aplicativo."""
    try:
        dados = {
            "ultimo_uso_iso": datetime.now().isoformat(),
            "motivo": motivo,
        }
        arquivo_ultimo_uso().write_text(json.dumps(dados, indent=2), encoding="utf-8")
    except Exception as e:
        logger.debug(f"[Uso24h] Falha ao gravar último uso: {e}")


def horas_sem_uso() -> float:
    """Retorna quantas horas se passaram desde o último uso registrado."""
    arq = arquivo_ultimo_uso()
    if not arq.exists():
        registrar_uso_agora("inicializacao_controle")
        return 0.0
    try:
        dados = json.loads(arq.read_text(encoding="utf-8"))
        dt_ultimo = datetime.fromisoformat(dados["ultimo_uso_iso"])
        delta = datetime.now() - dt_ultimo
        return max(0.0, delta.total_seconds() / 3600.0)
    except Exception:
        registrar_uso_agora("reset_leitura")
        return 0.0


def obter_comando_executavel(argumento: str = "--autostart") -> str:
    """Retorna o comando completo para executar o .exe compilado ou o script Python."""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" {argumento}'.strip()
    script_path = os.path.abspath(__file__)
    return f'"{sys.executable}" "{script_path}" {argumento}'.strip()


def verificar_inicio_automatico() -> bool:
    """Verifica se o aplicativo está registrado na inicialização do usuário (HKCU)."""
    if os.name != "nt":
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_RUN_PATH, 0, winreg.KEY_READ) as key:
            valor, _ = winreg.QueryValueEx(key, APP_NAME)
            return bool(valor)
    except FileNotFoundError:
        return False
    except Exception:
        return False


def configurar_inicio_automatico(ativar: bool) -> bool:
    """Ativa ou desativa a inicialização automática no login do Windows (sem exigir Admin)."""
    if os.name != "nt":
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_RUN_PATH, 0, winreg.KEY_SET_VALUE) as key:
            if ativar:
                winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, obter_comando_executavel("--autostart"))
            else:
                try:
                    winreg.DeleteValue(key, APP_NAME)
                except FileNotFoundError:
                    pass
        return True
    except Exception as e:
        messagebox.showerror("Erro de Registro", f"Não foi possível alterar a inicialização automática:\n{e}")
        return False


def verificar_lembrete_24h_windows() -> bool:
    """Verifica se a tarefa agendada de checagem a cada 24h sem uso existe no Windows."""
    if os.name != "nt":
        return False
    try:
        res = subprocess.run(
            ["schtasks", "/Query", "/TN", TASK_24H_NAME],
            capture_output=True,
            text=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        return res.returncode == 0
    except Exception:
        return False


def configurar_lembrete_24h_windows(ativar: bool) -> bool:
    """Cria ou remove a Tarefa Agendada do Windows (nível usuário) que checa 24h sem uso."""
    if os.name != "nt":
        return False
    try:
        if ativar:
            cmd_exec = obter_comando_executavel("--check-24h")
            res = subprocess.run(
                [
                    "schtasks",
                    "/Create",
                    "/F",
                    "/SC",
                    "HOURLY",
                    "/MO",
                    "1",
                    "/TN",
                    TASK_24H_NAME,
                    "/TR",
                    cmd_exec,
                ],
                capture_output=True,
                text=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            if res.returncode != 0:
                logger.warning(f"[Agendador24h] Falha ao criar tarefa: {res.stderr.strip()}")
                return False
            return True
        else:
            subprocess.run(
                ["schtasks", "/Delete", "/F", "/TN", TASK_24H_NAME],
                capture_output=True,
                text=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            return True
    except Exception as e:
        logger.warning(f"[Agendador24h] Erro ao configurar lembrete 24h: {e}")
        return False


def garantir_instancia_unica() -> bool:
    """Evita abrir duas janelas simultâneas do Agente Protocolo no Windows."""
    if os.name != "nt":
        return True
    kernel32 = ctypes.windll.kernel32
    mutex = kernel32.CreateMutexW(None, False, "Global\\AgenteProtocolo_SESP_CTIC_Mutex")
    ultimo_erro = kernel32.GetLastError()
    if ultimo_erro == 183:  # ERROR_ALREADY_EXISTS
        return False
    return bool(mutex)


def notificar_windows(titulo: str, mensagem: str) -> None:
    if os.name != "nt":
        return
    titulo_esc = titulo.replace("'", "''")
    msg_esc = mensagem.replace("'", "''")
    script_ps = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$n = New-Object System.Windows.Forms.NotifyIcon; "
        "$n.Icon = [System.Drawing.SystemIcons]::Information; "
        "$n.Visible = $true; "
        f"$n.ShowBalloonTip(7000, '{titulo_esc}', '{msg_esc}', [System.Windows.Forms.ToolTipIcon]::Info); "
        "Start-Sleep -Seconds 2; $n.Dispose()"
    )
    try:
        subprocess.Popen(
            ["powershell", "-WindowStyle", "Hidden", "-NoProfile", "-Command", script_ps],
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except Exception as e:
        logger.debug(f"[Notificação] Falha ao exibir alerta do Windows: {e}")


def verificar_ollama_local(base_url: str) -> tuple[bool, str]:
    ativo, msg_srv = garantir_ollama_ativo(base_url)
    if not ativo:
        return False, msg_srv

    modelos = listar_modelos_ollama(base_url)
    if modelos:
        return True, f"Ollama ativo! Modelos disponíveis: {', '.join(modelos)}"
    return False, "SEM_MODELO"


class AgenteProtocoloApp:
    def __init__(self, autostart: bool = False, lembrete_24h: bool = False):
        self.autostart = autostart
        self.lembrete_24h = lembrete_24h

        # Registra que o usuário interagiu/abriu o app agora
        registrar_uso_agora("lembrete_24h" if lembrete_24h else "abertura_app")

        self.root = tk.Tk()
        self.root.title("Agente de Triagem — e-Protocolo PR")
        self.root.resizable(False, False)
        self.root.configure(bg="#F4F6F9")
        try:
            ico = obter_pasta_recurso(os.path.join("assets", "agente_protocolo.ico"))
            if os.path.exists(ico):
                self.root.iconbitmap(default=ico)
                from PIL import Image, ImageTk
                self._icone_app = ImageTk.PhotoImage(Image.open(ico))
                self.root.iconphoto(True, self._icone_app)
        except Exception:
            pass

        self.style = ttk.Style()
        try:
            self.style.theme_use("clam")
        except Exception:
            pass
        self._configurar_estilos()

        if perfil_usuario_configurado():
            self._mostrar_popup_diario()
        else:
            self._mostrar_tela_configuracao(primeira_vez=True)

        self._trazer_para_frente()

    def _trazer_para_frente(self):
        try:
            self.root.deiconify()
            self.root.lift()
            self.root.attributes("-topmost", True)
            self.root.after(1500, lambda: self.root.attributes("-topmost", False))
        except Exception:
            pass

    def _configurar_estilos(self):
        self.style.configure("Card.TFrame", background="#FFFFFF")
        self.style.configure("Bg.TFrame", background="#F4F6F9")
        self.style.configure("Titulo.TLabel", background="#FFFFFF", foreground="#1B2A4A", font=("Segoe UI", 12, "bold"))
        self.style.configure("Sub.TLabel", background="#FFFFFF", foreground="#4A5568", font=("Segoe UI", 9))
        self.style.configure("Alerta.TLabel", background="#FFFFFF", foreground="#B7791F", font=("Segoe UI", 9, "bold"))
        self.style.configure("Campo.TLabel", background="#FFFFFF", foreground="#2D3748", font=("Segoe UI", 9, "bold"))
        self.style.configure("Card.TCheckbutton", background="#FFFFFF", foreground="#2D3748", font=("Segoe UI", 9))
        self.style.configure("Primario.TButton", font=("Segoe UI", 9, "bold"), padding=(10, 7))
        self.style.configure("Secundario.TButton", font=("Segoe UI", 9), padding=(8, 6))

    def _centralizar_janela(self, largura: int, altura: int, discreto_canto: bool = False):
        self.root.update_idletasks()
        tela_w = self.root.winfo_screenwidth()
        tela_h = self.root.winfo_screenheight()
        if discreto_canto:
            x = max(20, tela_w - largura - 30)
            y = max(20, tela_h - altura - 70)
        else:
            x = (tela_w - largura) // 2
            y = max(15, (tela_h - altura) // 2)
        self.root.geometry(f"{largura}x{altura}+{x}+{y}")

    def _limpar_tela(self):
        for w in self.root.winfo_children():
            w.destroy()

    def _mostrar_tela_configuracao(self, primeira_vez: bool = False):
        self._limpar_tela()
        self._centralizar_janela(545, 815, discreto_canto=False)

        usuario_atual, senha_atual = carregar_credenciais_seguras()
        cfg_atual = carregar_config_usuario()

        container = ttk.Frame(self.root, style="Card.TFrame", padding=20)
        container.pack(fill="both", expand=True, padx=14, pady=14)

        titulo = "Configuração Inicial — e-Protocolo" if primeira_vez else "Configurações do Usuário"
        ttk.Label(container, text=titulo, style="Titulo.TLabel").pack(anchor="w")
        ttk.Label(
            container,
            text="Suas credenciais são criptografadas com segurança nativa do Windows (DPAPI).",
            style="Sub.TLabel",
        ).pack(anchor="w", pady=(2, 10))

        var_cpf = tk.StringVar(value=usuario_atual or settings.USUARIO_PROTOCOLO)
        var_senha = tk.StringVar(value=senha_atual or settings.SENHA_PROTOCOLO)
        var_nova_caixa = tk.StringVar()
        var_atribuicao = tk.StringVar(value=str(cfg_atual.get("ATRIBUICAO_SETOR") or settings.ATRIBUICAO_SETOR))
        var_modelo_ia = tk.StringVar(value=str(cfg_atual.get("OLLAMA_MODEL") or settings.OLLAMA_MODEL))
        var_threads = tk.StringVar(value=str(cfg_atual.get("OLLAMA_NUM_THREAD") or settings.OLLAMA_NUM_THREAD))
        var_docx = tk.StringVar(value=str(cfg_atual.get("CAMINHO_MODELO_USUARIO") or ""))
        var_pasta_modelos = tk.StringVar(
            value=str(cfg_atual.get("PASTA_MODELOS_RESPOSTA") or settings.PASTA_MODELOS_RESPOSTA)
        )
        var_pasta_relatorios = tk.StringVar(
            value=str(cfg_atual.get("PASTA_RELATORIOS") or "")
        )

        autostart_inicial = True if primeira_vez else verificar_inicio_automatico()
        lembrete_24h_inicial = True if primeira_vez else verificar_lembrete_24h_windows()
        var_autostart = tk.BooleanVar(value=autostart_inicial)
        var_lembrete_24h = tk.BooleanVar(value=lembrete_24h_inicial)

        def adicionar_campo(rotulo: str, var: tk.StringVar, secreto: bool = False):
            ttk.Label(container, text=rotulo, style="Campo.TLabel").pack(anchor="w", pady=(6, 2))
            entry = ttk.Entry(container, textvariable=var, show="*" if secreto else "", width=58)
            entry.pack(fill="x")
            return entry

        adicionar_campo("CPF / Usuário do e-Protocolo:", var_cpf)
        adicionar_campo("Senha do e-Protocolo:", var_senha, secreto=True)

        ttk.Label(
            container,
            text="Minhas Caixas / Setores (adicione uma ou mais, ex: SESP/CTIC/SGD):",
            style="Campo.TLabel",
        ).pack(anchor="w", pady=(8, 2))

        linha_add_caixa = ttk.Frame(container, style="Card.TFrame")
        linha_add_caixa.pack(fill="x")
        entry_caixa = ttk.Entry(linha_add_caixa, textvariable=var_nova_caixa)
        entry_caixa.pack(side="left", fill="x", expand=True, padx=(0, 6))

        linha_lista_caixas = ttk.Frame(container, style="Card.TFrame")
        linha_lista_caixas.pack(fill="x", pady=(4, 2))
        lista_caixas = tk.Listbox(linha_lista_caixas, height=3, activestyle="none")
        lista_caixas.pack(side="left", fill="x", expand=True, padx=(0, 6))

        setores_iniciais = cfg_atual.get("SETORES_USUARIO") or settings.SETORES_USUARIO
        if not setores_iniciais:
            setor_legado = str(cfg_atual.get("SETOR_PROTOCOLO") or settings.SETOR_PROTOCOLO).strip()
            setores_iniciais = [setor_legado] if setor_legado else []

        for s in setores_iniciais:
            if s and str(s).strip():
                lista_caixas.insert(tk.END, str(s).strip())

        def adicionar_caixa():
            valor = var_nova_caixa.get().strip()
            if not valor:
                return
            existentes = [lista_caixas.get(i).upper() for i in range(lista_caixas.size())]
            if valor.upper() not in existentes:
                lista_caixas.insert(tk.END, valor)
            var_nova_caixa.set("")

        def remover_caixa():
            sel = lista_caixas.curselection()
            for idx in reversed(sel):
                lista_caixas.delete(idx)

        entry_caixa.bind("<Return>", lambda _e: adicionar_caixa())
        ttk.Button(linha_add_caixa, text="+ Adicionar", style="Secundario.TButton", command=adicionar_caixa).pack(
            side="right"
        )
        ttk.Button(linha_lista_caixas, text="Remover", style="Secundario.TButton", command=remover_caixa).pack(
            side="right", anchor="n"
        )

        adicionar_campo("Atribuição / Papel do Setor (ex: Governança de Dados, Sistemas, Contratos):", var_atribuicao)

        linha_ia = ttk.Frame(container, style="Card.TFrame")
        linha_ia.pack(fill="x", pady=(8, 2))
        col_esq = ttk.Frame(linha_ia, style="Card.TFrame")
        col_esq.pack(side="left", fill="x", expand=True, padx=(0, 8))
        ttk.Label(col_esq, text="Modelo Ollama:", style="Campo.TLabel").pack(anchor="w")
        modelos_detectados = listar_modelos_ollama(settings.OLLAMA_BASE_URL) or [
            "llama3.1:8b",
            "llama3.1-8b",
            "llama3.2:latest",
        ]
        combo_modelo = ttk.Combobox(col_esq, textvariable=var_modelo_ia, values=modelos_detectados)
        combo_modelo.pack(fill="x")

        col_dir = ttk.Frame(linha_ia, style="Card.TFrame", width=120)
        col_dir.pack(side="left")
        ttk.Label(col_dir, text="Limite CPU (threads):", style="Campo.TLabel").pack(anchor="w")
        ttk.Entry(col_dir, textvariable=var_threads, width=12).pack(fill="x")

        ttk.Label(
            container,
            text="Pasta com seus Modelos de Resposta (.pdf, .docx, .txt, .md) — opcional:",
            style="Campo.TLabel",
        ).pack(anchor="w", pady=(8, 2))

        linha_pasta_modelos = ttk.Frame(container, style="Card.TFrame")
        linha_pasta_modelos.pack(fill="x")
        ttk.Entry(linha_pasta_modelos, textvariable=var_pasta_modelos).pack(
            side="left", fill="x", expand=True, padx=(0, 6)
        )

        def escolher_pasta_modelos():
            pasta = filedialog.askdirectory(title="Selecione a pasta com seus modelos de resposta")
            if pasta:
                var_pasta_modelos.set(pasta)

        ttk.Button(
            linha_pasta_modelos, text="Limpar", style="Secundario.TButton", command=lambda: var_pasta_modelos.set("")
        ).pack(side="right")
        ttk.Button(
            linha_pasta_modelos, text="Procurar...", style="Secundario.TButton", command=escolher_pasta_modelos
        ).pack(side="right", padx=(0, 4))

        ttk.Label(
            container,
            text="Pasta para salvar Relatórios e Despachos (.docx) — opcional (vazio usa padrão):",
            style="Campo.TLabel",
        ).pack(anchor="w", pady=(8, 2))

        linha_pasta_rel = ttk.Frame(container, style="Card.TFrame")
        linha_pasta_rel.pack(fill="x")
        ttk.Entry(linha_pasta_rel, textvariable=var_pasta_relatorios).pack(
            side="left", fill="x", expand=True, padx=(0, 6)
        )

        def escolher_pasta_relatorios():
            pasta = filedialog.askdirectory(title="Selecione a pasta onde deseja salvar seus relatórios e despachos")
            if pasta:
                var_pasta_relatorios.set(pasta)

        ttk.Button(
            linha_pasta_rel, text="Limpar", style="Secundario.TButton", command=lambda: var_pasta_relatorios.set("")
        ).pack(side="right")
        ttk.Button(
            linha_pasta_rel, text="Procurar...", style="Secundario.TButton", command=escolher_pasta_relatorios
        ).pack(side="right", padx=(0, 4))

        ttk.Label(
            container,
            text="Modelo de Despacho Word (.docx) personalizado (opcional — vazio usa o padrão):",
            style="Campo.TLabel",
        ).pack(anchor="w", pady=(8, 2))

        linha_docx = ttk.Frame(container, style="Card.TFrame")
        linha_docx.pack(fill="x")
        ttk.Entry(linha_docx, textvariable=var_docx).pack(side="left", fill="x", expand=True, padx=(0, 6))

        def escolher_docx():
            arq = filedialog.askopenfilename(
                title="Selecione seu modelo de despacho (.docx)",
                filetypes=[("Documentos Word", "*.docx")],
            )
            if arq:
                var_docx.set(arq)

        ttk.Button(linha_docx, text="Procurar...", style="Secundario.TButton", command=escolher_docx).pack(side="right")

        ttk.Checkbutton(
            container,
            text="Iniciar automaticamente ao ligar o computador (abrir menu no login)",
            variable=var_autostart,
            style="Card.TCheckbutton",
        ).pack(anchor="w", pady=(10, 2))

        ttk.Checkbutton(
            container,
            text="Lembrar a cada 24 horas sem uso e perguntar se desejo rodar novamente",
            variable=var_lembrete_24h,
            style="Card.TCheckbutton",
        ).pack(anchor="w", pady=(2, 2))

        lbl_status_ollama = ttk.Label(container, text="", style="Sub.TLabel", wraplength=480)
        lbl_status_ollama.pack(anchor="w", pady=(4, 4))

        def testar_ollama():
            ok, msg = verificar_ollama_local(settings.OLLAMA_BASE_URL)
            if not ok and msg == "SEM_MODELO":
                lbl_status_ollama.configure(
                    text="Ollama ativo, mas sem nenhum modelo instalado. Clique em Salvar e ao iniciar ele baixa sozinho!",
                    foreground="#B7791F",
                )
                return
            lbl_status_ollama.configure(text=msg, foreground="#1E7E34" if ok else "#C53030")
            if ok:
                novos_modelos = listar_modelos_ollama(settings.OLLAMA_BASE_URL)
                if novos_modelos:
                    combo_modelo.configure(values=novos_modelos)

        def salvar_e_continuar():
            cpf = var_cpf.get().strip()
            senha = var_senha.get()
            if var_nova_caixa.get().strip():
                adicionar_caixa()
            setores = [lista_caixas.get(i).strip() for i in range(lista_caixas.size()) if lista_caixas.get(i).strip()]

            if not cpf or not senha or not setores:
                messagebox.showwarning("Campos obrigatórios", "Preencha CPF, Senha e ao menos uma Caixa para continuar.")
                return
            try:
                threads_int = max(1, int(var_threads.get().strip() or "4"))
            except ValueError:
                threads_int = 4

            salvar_credenciais_seguras(cpf, senha)
            salvar_config_usuario(
                setor=setores[0],
                setores_usuario=setores,
                atribuicao_setor=var_atribuicao.get().strip(),
                pasta_modelos_resposta=var_pasta_modelos.get().strip(),
                pasta_relatorios=var_pasta_relatorios.get().strip(),
                modelo_docx_origem=var_docx.get().strip() or None,
                ollama_model=var_modelo_ia.get().strip() or "llama3.1-8b",
                ollama_num_thread=threads_int,
                headless=True,
            )
            configurar_inicio_automatico(var_autostart.get())
            configurar_lembrete_24h_windows(var_lembrete_24h.get())
            registrar_uso_agora("configuracao_salva")

            novas = carregar_settings()
            for campo in type(novas).model_fields:
                setattr(settings, campo, getattr(novas, campo))

            messagebox.showinfo("Salvo", "Configurações salvas com segurança no seu perfil Windows!")
            self._mostrar_popup_diario()

        botoes = ttk.Frame(container, style="Card.TFrame")
        botoes.pack(fill="x", pady=(8, 0))
        ttk.Button(botoes, text="Testar Ollama", style="Secundario.TButton", command=testar_ollama).pack(side="left")
        if not primeira_vez:
            ttk.Button(
                botoes, text="Voltar", style="Secundario.TButton", command=self._mostrar_popup_diario
            ).pack(side="left", padx=6)
        ttk.Button(botoes, text="Salvar e Continuar", style="Primario.TButton", command=salvar_e_continuar).pack(
            side="right"
        )

    def _mostrar_popup_diario(self):
        self._limpar_tela()
        pendentes_aprov = listar_despachos_pendentes_aprovacao()
        altura_janela = 395 if self.lembrete_24h else 370
        self._centralizar_janela(435, altura_janela, discreto_canto=True)

        container = ttk.Frame(self.root, style="Card.TFrame", padding=18)
        container.pack(fill="both", expand=True, padx=12, pady=12)

        caixas_txt = ", ".join(settings.SETORES_USUARIO) if settings.SETORES_USUARIO else settings.SETOR_PROTOCOLO
        ttk.Label(container, text="Agente de Triagem — e-Protocolo", style="Titulo.TLabel").pack(anchor="w")

        if self.lembrete_24h:
            ttk.Label(
                container,
                text="⏰ Já faz 24 horas desde o último uso. Deseja rodar novamente?",
                style="Alerta.TLabel",
                wraplength=390,
            ).pack(anchor="w", pady=(4, 2))

        ttk.Label(
            container,
            text=f"Caixas ativas: {caixas_txt}\nO que você deseja fazer agora?",
            style="Sub.TLabel",
            wraplength=390,
        ).pack(anchor="w", pady=(4, 12))

        ttk.Button(
            container,
            text="⚡ Resumo Rápido (apenas leitura e alertas)",
            style="Primario.TButton",
            command=lambda: self._iniciar_execucao(modo_rapido=True),
        ).pack(fill="x", pady=3)

        ttk.Button(
            container,
            text="📄 Análise Completa + Gerador de Despacho (.docx)",
            style="Primario.TButton",
            command=lambda: self._iniciar_execucao(modo_rapido=False),
        ).pack(fill="x", pady=3)

        ttk.Button(
            container,
            text="🎓 Modo Aprendizado (Varrer Caixas e Aprender Respostas)",
            style="Secundario.TButton",
            command=self._iniciar_aprendizado,
        ).pack(fill="x", pady=3)

        ttk.Button(
            container,
            text=f"✅ Aprovar Despachos para Conhecimento ({len(pendentes_aprov)})",
            style="Secundario.TButton",
            command=self._mostrar_tela_aprovacao,
        ).pack(fill="x", pady=3)

        rodape = ttk.Frame(container, style="Card.TFrame")
        rodape.pack(fill="x", pady=(12, 0))
        ttk.Button(
            rodape,
            text="⚙ Configurar",
            style="Secundario.TButton",
            command=lambda: self._mostrar_tela_configuracao(primeira_vez=False),
        ).pack(side="left")
        ttk.Button(rodape, text="Agora não", style="Secundario.TButton", command=self.root.destroy).pack(side="right")

    def _baixar_modelo_e_iniciar(self, modelo_alvo: str, modo_rapido: bool):
        self._limpar_tela()
        self._centralizar_janela(430, 200, discreto_canto=True)

        container = ttk.Frame(self.root, style="Card.TFrame", padding=18)
        container.pack(fill="both", expand=True, padx=12, pady=12)

        ttk.Label(container, text="Preparando Cérebro da IA...", style="Titulo.TLabel").pack(anchor="w")
        lbl_dl = ttk.Label(
            container,
            text=f"Baixando modelo '{modelo_alvo}' no Ollama (apenas na 1ª vez)...",
            style="Sub.TLabel",
            wraplength=390,
        )
        lbl_dl.pack(anchor="w", pady=(6, 12))

        barra = ttk.Progressbar(container, mode="indeterminate")
        barra.pack(fill="x", pady=(0, 10))
        barra.start(15)

        def tarefa_download():
            ok, msg = baixar_modelo_ollama(
                settings.OLLAMA_BASE_URL,
                modelo_alvo,
                ao_atualizar=lambda st: self.root.after(0, lambda: lbl_dl.configure(text=f"{modelo_alvo}: {st}")),
            )
            if ok:
                self.root.after(0, lambda: self._iniciar_execucao(modo_rapido=modo_rapido))
            else:
                self.root.after(0, lambda: (messagebox.showerror("Erro no Download", msg), self._mostrar_popup_diario()))

        threading.Thread(target=tarefa_download, daemon=True).start()

    def _iniciar_execucao(self, modo_rapido: bool):
        registrar_uso_agora("resumo_rapido" if modo_rapido else "analise_completa")

        ok, msg_ollama = verificar_ollama_local(settings.OLLAMA_BASE_URL)
        if not ok:
            if msg_ollama == "SEM_MODELO":
                modelo_padrao_dl = settings.OLLAMA_MODEL_RAPIDO if modo_rapido else settings.OLLAMA_MODEL
                if modelo_padrao_dl == "llama3.1-8b":
                    modelo_padrao_dl = "llama3.2:latest"
                if messagebox.askyesno(
                    "Modelo de IA não encontrado",
                    f"O Ollama está ativo, mas ainda não tem nenhum modelo instalado.\n\n"
                    f"Deseja baixar automaticamente o modelo '{modelo_padrao_dl}' (~2 GB) agora?",
                ):
                    self._baixar_modelo_e_iniciar(modelo_padrao_dl, modo_rapido)
                return
            messagebox.showerror("Ollama Offline", msg_ollama)
            return

        self._limpar_tela()
        self._centralizar_janela(435, 225, discreto_canto=True)

        container = ttk.Frame(self.root, style="Card.TFrame", padding=18)
        container.pack(fill="both", expand=True, padx=12, pady=12)

        modo_txt = "Resumo Rápido" if modo_rapido else "Análise Completa + Despacho (.docx)"
        ttk.Label(container, text="Triagem em Segundo Plano", style="Titulo.TLabel").pack(anchor="w")
        lbl_status = ttk.Label(
            container,
            text=f"Modo: {modo_txt}\nAutenticando e mapeando protocolos nas caixas...",
            style="Sub.TLabel",
            wraplength=390,
        )
        lbl_status.pack(anchor="w", pady=(6, 10))

        barra = ttk.Progressbar(container, mode="indeterminate")
        barra.pack(fill="x", pady=(0, 12))
        barra.start(15)

        ttk.Button(
            container,
            text="Minimizar para a Barra de Tarefas",
            style="Secundario.TButton",
            command=self.root.iconify,
        ).pack(anchor="e")

        def ao_progresso(concluidos: int, total: int, mensagem: str):
            self.root.after(0, lambda c=concluidos, t=total, m=mensagem: self._atualizar_barra_status(barra, lbl_status, c, t, m))

        def tarefa():
            try:
                caminho_painel = run_agent(modo_rapido=modo_rapido, ao_atualizar_progresso=ao_progresso)
                self.root.after(0, lambda p=caminho_painel: self._ao_concluir(p, erro=None))
            except Exception as e:
                erro_msg = str(e)
                self.root.after(0, lambda msg=erro_msg: self._ao_concluir("", erro=msg))

        threading.Thread(target=tarefa, daemon=True).start()

    def _iniciar_aprendizado(self):
        registrar_uso_agora("modo_aprendizado")

        ok, msg_ollama = verificar_ollama_local(settings.OLLAMA_BASE_URL)
        if not ok:
            if msg_ollama == "SEM_MODELO":
                modelo_padrao_dl = "llama3.2:latest" if settings.OLLAMA_MODEL == "llama3.1-8b" else settings.OLLAMA_MODEL
                if messagebox.askyesno(
                    "Modelo de IA não encontrado",
                    f"O Ollama está ativo, mas ainda não tem nenhum modelo instalado.\n\n"
                    f"Deseja baixar automaticamente o modelo '{modelo_padrao_dl}' (~2 GB) agora?",
                ):
                    self._baixar_modelo_e_iniciar(modelo_padrao_dl, modo_rapido=False)
                return
            messagebox.showerror("Ollama Offline", msg_ollama)
            return

        self._limpar_tela()
        self._centralizar_janela(435, 225, discreto_canto=True)

        container = ttk.Frame(self.root, style="Card.TFrame", padding=18)
        container.pack(fill="both", expand=True, padx=12, pady=12)

        ttk.Label(container, text="🎓 Modo Aprendizado em Execução", style="Titulo.TLabel").pack(anchor="w")
        lbl_status = ttk.Label(
            container,
            text="Varrendo as caixas do setor por amostragem de assuntos...\nOs PDFs são lidos em memória e apagados após a extração.",
            style="Sub.TLabel",
            wraplength=390,
        )
        lbl_status.pack(anchor="w", pady=(6, 10))

        barra = ttk.Progressbar(container, mode="indeterminate")
        barra.pack(fill="x", pady=(0, 12))
        barra.start(15)

        ttk.Button(
            container,
            text="Minimizar para a Barra de Tarefas",
            style="Secundario.TButton",
            command=self.root.iconify,
        ).pack(anchor="e")

        def ao_progresso(concluidos: int, total: int, mensagem: str):
            self.root.after(0, lambda c=concluidos, t=total, m=mensagem: self._atualizar_barra_status(barra, lbl_status, c, t, m))

        def tarefa_aprender():
            try:
                caminho_regras = executar_aprendizado_setores(max_por_tema=2, ao_atualizar_progresso=ao_progresso)
                self.root.after(0, lambda p=caminho_regras: self._ao_concluir(p, erro=None, aprendizado=True))
            except Exception as e:
                erro_msg = str(e)
                self.root.after(0, lambda msg=erro_msg: self._ao_concluir("", erro=msg, aprendizado=True))

        threading.Thread(target=tarefa_aprender, daemon=True).start()

    def _atualizar_barra_status(self, barra: ttk.Progressbar, lbl_status: ttk.Label, concluidos: int, total: int, mensagem: str):
        if total > 0:
            if str(barra.cget("mode")) != "determinate":
                barra.stop()
                barra.configure(mode="determinate")
            pct = int((concluidos / total) * 100)
            barra.configure(maximum=total, value=concluidos)
            lbl_status.configure(text=f"{mensagem} ({pct}%)")
        else:
            lbl_status.configure(text=mensagem)

    def _ao_concluir(self, caminho_painel: str, erro: str | None, aprendizado: bool = False):
        registrar_uso_agora("conclusao_aprendizado" if aprendizado else "conclusao_triagem")

        if erro:
            notificar_windows("Agente e-Protocolo — Atenção", "Ocorreu um erro durante a triagem. Verifique os logs.")
            messagebox.showerror("Erro na Triagem", f"Falha durante a execução:\n{erro}")
            self._mostrar_popup_diario()
            return

        titulo_notif = "Aprendizado Concluído!" if aprendizado else "Triagem e-Protocolo Concluída!"
        resumo_pend_notif = ""
        if not aprendizado and caminho_painel and os.path.exists(caminho_painel):
            try:
                import re as _re
                with open(caminho_painel, "r", encoding="utf-8") as _f:
                    m = _re.search(r"\*\*Em Minhas Pendências:\*\*\s*(\d+)", _f.read())
                if m:
                    qtd_p = int(m.group(1))
                    resumo_pend_notif = (
                        f"Minhas Pendências: {qtd_p} protocolo(s) na caixa. "
                        if qtd_p > 0
                        else "Minhas Pendências: 0 protocolo(s) na caixa. "
                    )
            except Exception:
                pass

        msg_notif = (
            "Base de conhecimento e regras aprendidas atualizadas!"
            if aprendizado
            else f"{resumo_pend_notif}Veja o panorama completo e os despachos em relatorios/."
        )
        notificar_windows(titulo_notif, msg_notif)

        self._limpar_tela()
        pendentes_aprov = listar_despachos_pendentes_aprovacao() if not aprendizado else []
        altura_conc = 265 if pendentes_aprov else 225
        self._centralizar_janela(430, altura_conc, discreto_canto=True)
        self._trazer_para_frente()

        container = ttk.Frame(self.root, style="Card.TFrame", padding=18)
        container.pack(fill="both", expand=True, padx=12, pady=12)

        titulo_tela = "🎓 Aprendizado Concluído!" if aprendizado else "✅ Triagem Concluída!"
        sub_tela = (
            "As regras aprendidas foram salvas e já serão usadas nos próximos despachos."
            if aprendizado
            else "Os relatórios e minutas de despacho foram salvos com sucesso."
        )
        ttk.Label(container, text=titulo_tela, style="Titulo.TLabel").pack(anchor="w")
        ttk.Label(container, text=sub_tela, style="Sub.TLabel").pack(anchor="w", pady=(4, 14))

        def abrir_painel():
            if caminho_painel and os.path.exists(caminho_painel):
                os.startfile(os.path.abspath(caminho_painel))

        def abrir_pasta():
            pasta = os.path.abspath(settings.PASTA_RELATORIOS)
            os.makedirs(pasta, exist_ok=True)
            os.startfile(pasta)

        ttk.Button(container, text="📋 Abrir Painel Consolidado do Dia", style="Primario.TButton", command=abrir_painel).pack(
            fill="x", pady=3
        )
        ttk.Button(container, text="📂 Abrir Pasta de Despachos (relatorios)", style="Secundario.TButton", command=abrir_pasta).pack(
            fill="x", pady=3
        )
        if pendentes_aprov:
            ttk.Button(
                container,
                text=f"✅ Aprovar Despachos para Conhecimento ({len(pendentes_aprov)})",
                style="Secundario.TButton",
                command=self._mostrar_tela_aprovacao,
            ).pack(fill="x", pady=3)
        ttk.Button(container, text="Fechar", style="Secundario.TButton", command=self.root.destroy).pack(
            anchor="e", pady=(8, 0)
        )

    def _mostrar_tela_aprovacao(self):
        self._limpar_tela()
        self._centralizar_janela(660, 480, discreto_canto=False)

        container = ttk.Frame(self.root, style="Card.TFrame", padding=18)
        container.pack(fill="both", expand=True, padx=12, pady=12)

        ttk.Label(container, text="Aprovar Despachos para a Matriz de Conhecimento", style="Titulo.TLabel").pack(
            anchor="w"
        )
        ttk.Label(
            container,
            text="Abra o .docx para conferir/editar no Word. Ao aprovar, o arquivo vai para 'aprovados/' e vira referência prioritária.",
            style="Sub.TLabel",
            wraplength=610,
        ).pack(anchor="w", pady=(4, 10))

        pendentes = listar_despachos_pendentes_aprovacao()
        if not pendentes:
            ttk.Label(
                container,
                text="Nenhum despacho pendente de aprovação na pasta de relatórios.",
                style="Sub.TLabel",
            ).pack(anchor="w", pady=20)
        else:
            canvas = tk.Canvas(container, bg="#FFFFFF", highlightthickness=0)
            scrollbar = ttk.Scrollbar(container, orient="vertical", command=canvas.yview)
            lista_frame = ttk.Frame(canvas, style="Card.TFrame")
            lista_frame.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
            canvas.create_window((0, 0), window=lista_frame, anchor="nw")
            canvas.configure(yscrollcommand=scrollbar.set)
            canvas.pack(side="left", fill="both", expand=True)
            scrollbar.pack(side="right", fill="y")

            for item in pendentes:
                card = ttk.Frame(lista_frame, style="Card.TFrame", padding=8)
                card.pack(fill="x", pady=4)
                ttk.Label(
                    card,
                    text=f"Protocolo {item['protocolo']} — {item['assunto'][:75]}",
                    style="Campo.TLabel",
                ).pack(anchor="w")

                linha_btns = ttk.Frame(card, style="Card.TFrame")
                linha_btns.pack(fill="x", pady=(4, 0))

                def abrir_word(arq=item["arquivo_docx"]):
                    if os.path.exists(arq):
                        os.startfile(os.path.abspath(arq))

                def aprovar_item(arq=item["arquivo_docx"], prot=item["protocolo"]):
                    try:
                        aprovar_despacho_para_matriz(arq)
                        messagebox.showinfo(
                            "Aprovado",
                            f"Despacho {prot} aprovado, movido para 'aprovados/' e adicionado à matriz de conhecimento!",
                        )
                        self._mostrar_tela_aprovacao()
                    except Exception as e:
                        messagebox.showerror("Não foi possível aprovar", str(e))

                def descartar_item(arq=item["arquivo_docx"]):
                    descartar_despacho_aprovacao(arq)
                    self._mostrar_tela_aprovacao()

                ttk.Button(linha_btns, text="Abrir no Word", style="Secundario.TButton", command=abrir_word).pack(
                    side="left"
                )
                ttk.Button(
                    linha_btns, text="✅ Aprovar e Aprender", style="Primario.TButton", command=aprovar_item
                ).pack(side="left", padx=6)
                ttk.Button(linha_btns, text="Descartar", style="Secundario.TButton", command=descartar_item).pack(
                    side="left"
                )
                ttk.Separator(lista_frame, orient="horizontal").pack(fill="x", pady=2)

        rodape = ttk.Frame(container, style="Card.TFrame")
        rodape.pack(fill="x", pady=(10, 0))
        ttk.Button(rodape, text="Voltar", style="Secundario.TButton", command=self._mostrar_popup_diario).pack(
            side="right"
        )

    def iniciar(self):
        self.root.mainloop()


if __name__ == "__main__":
    if not garantir_instancia_unica():
        sys.exit(0)

    modo_check_24h = "--check-24h" in sys.argv
    iniciado_com_windows = "--autostart" in sys.argv

    if modo_check_24h:
        if horas_sem_uso() < INTERVALO_INATIVIDADE_HORAS:
            sys.exit(0)

    if iniciado_com_windows:
        time.sleep(8)

    app = AgenteProtocoloApp(autostart=iniciado_com_windows, lembrete_24h=modo_check_24h)
    app.iniciar()