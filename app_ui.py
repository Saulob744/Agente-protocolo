import os
import subprocess
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from config.settings import carregar_settings, settings
from main import run_agent
from src.ai.learner import executar_aprendizado_setores
from src.utils.logger import get_logger
from src.utils.ollama_client import (
    baixar_modelo_ollama,
    garantir_ollama_ativo,
    listar_modelos_ollama,
)
from src.utils.user_profile import (
    carregar_config_usuario,
    carregar_credenciais_seguras,
    perfil_usuario_configurado,
    salvar_config_usuario,
    salvar_credenciais_seguras,
)

logger = get_logger(__name__)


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
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("Agente de Triagem — e-Protocolo PR")
        self.root.resizable(False, False)
        self.root.configure(bg="#F4F6F9")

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

    def _configurar_estilos(self):
        self.style.configure("Card.TFrame", background="#FFFFFF")
        self.style.configure("Bg.TFrame", background="#F4F6F9")
        self.style.configure("Titulo.TLabel", background="#FFFFFF", foreground="#1B2A4A", font=("Segoe UI", 12, "bold"))
        self.style.configure("Sub.TLabel", background="#FFFFFF", foreground="#4A5568", font=("Segoe UI", 9))
        self.style.configure("Campo.TLabel", background="#FFFFFF", foreground="#2D3748", font=("Segoe UI", 9, "bold"))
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
            y = (tela_h - altura) // 2
        self.root.geometry(f"{largura}x{altura}+{x}+{y}")

    def _limpar_tela(self):
        for w in self.root.winfo_children():
            w.destroy()

    def _mostrar_tela_configuracao(self, primeira_vez: bool = False):
        self._limpar_tela()
        self._centralizar_janela(540, 690, discreto_canto=False)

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

        setores_iniciais = cfg_atual.get("SETORES_USUARIO") or settings.SETORES_USUARIO
        if not setores_iniciais:
            setor_legado = str(cfg_atual.get("SETOR_PROTOCOLO") or settings.SETOR_PROTOCOLO).strip()
            setores_iniciais = [setor_legado] if setor_legado else []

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

        lbl_status_ollama = ttk.Label(container, text="", style="Sub.TLabel", wraplength=480)
        lbl_status_ollama.pack(anchor="w", pady=(6, 4))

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
                modelo_docx_origem=var_docx.get().strip() or None,
                ollama_model=var_modelo_ia.get().strip() or "llama3.1-8b",
                ollama_num_thread=threads_int,
                headless=True,
            )

            novas = carregar_settings()
            for campo in type(novas).model_fields:
                setattr(settings, campo, getattr(novas, campo))

            messagebox.showinfo("Salvo", "Configurações salvas com segurança no seu perfil Windows!")
            self._mostrar_popup_diario()

        botoes = ttk.Frame(container, style="Card.TFrame")
        botoes.pack(fill="x", pady=(10, 0))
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
        self._centralizar_janela(430, 325, discreto_canto=True)

        container = ttk.Frame(self.root, style="Card.TFrame", padding=18)
        container.pack(fill="both", expand=True, padx=12, pady=12)

        caixas_txt = ", ".join(settings.SETORES_USUARIO) if settings.SETORES_USUARIO else settings.SETOR_PROTOCOLO
        ttk.Label(container, text="Agente de Triagem — e-Protocolo", style="Titulo.TLabel").pack(anchor="w")
        ttk.Label(
            container,
            text=f"Caixas ativas: {caixas_txt}\nEscolha como o agente deve atuar agora:",
            style="Sub.TLabel",
            wraplength=380,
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
        self._centralizar_janela(420, 200, discreto_canto=True)

        container = ttk.Frame(self.root, style="Card.TFrame", padding=18)
        container.pack(fill="both", expand=True, padx=12, pady=12)

        modo_txt = "Resumo Rápido" if modo_rapido else "Análise Completa + Despacho (.docx)"
        ttk.Label(container, text="Triagem em Segundo Plano", style="Titulo.TLabel").pack(anchor="w")
        ttk.Label(
            container,
            text=f"Modo: {modo_txt}\nTrabalhando sem travar seu PC (CPU limitada a {settings.OLLAMA_NUM_THREAD} threads)...",
            style="Sub.TLabel",
        ).pack(anchor="w", pady=(6, 12))

        barra = ttk.Progressbar(container, mode="indeterminate")
        barra.pack(fill="x", pady=(0, 12))
        barra.start(15)

        ttk.Button(
            container,
            text="Minimizar para a Barra de Tarefas",
            style="Secundario.TButton",
            command=self.root.iconify,
        ).pack(anchor="e")

        def tarefa():
            try:
                caminho_painel = run_agent(modo_rapido=modo_rapido)
                self.root.after(0, lambda p=caminho_painel: self._ao_concluir(p, erro=None))
            except Exception as e:
                erro_msg = str(e)
                self.root.after(0, lambda msg=erro_msg: self._ao_concluir("", erro=msg))

        threading.Thread(target=tarefa, daemon=True).start()

    def _iniciar_aprendizado(self):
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
        self._centralizar_janela(430, 210, discreto_canto=True)

        container = ttk.Frame(self.root, style="Card.TFrame", padding=18)
        container.pack(fill="both", expand=True, padx=12, pady=12)

        ttk.Label(container, text="🎓 Modo Aprendizado em Execução", style="Titulo.TLabel").pack(anchor="w")
        ttk.Label(
            container,
            text="Varrendo as caixas do setor por amostragem de assuntos...\nOs PDFs são lidos em memória e apagados após a extração.",
            style="Sub.TLabel",
        ).pack(anchor="w", pady=(6, 12))

        barra = ttk.Progressbar(container, mode="indeterminate")
        barra.pack(fill="x", pady=(0, 12))
        barra.start(15)

        ttk.Button(
            container,
            text="Minimizar para a Barra de Tarefas",
            style="Secundario.TButton",
            command=self.root.iconify,
        ).pack(anchor="e")

        def tarefa_aprender():
            try:
                caminho_regras = executar_aprendizado_setores(max_por_tema=2)
                self.root.after(0, lambda p=caminho_regras: self._ao_concluir(p, erro=None, aprendizado=True))
            except Exception as e:
                erro_msg = str(e)
                self.root.after(0, lambda msg=erro_msg: self._ao_concluir("", erro=msg, aprendizado=True))

        threading.Thread(target=tarefa_aprender, daemon=True).start()

    def _ao_concluir(self, caminho_painel: str, erro: str | None, aprendizado: bool = False):
        if erro:
            notificar_windows("Agente e-Protocolo — Atenção", "Ocorreu um erro durante a triagem. Verifique os logs.")
            messagebox.showerror("Erro na Triagem", f"Falha durante a execução:\n{erro}")
            self._mostrar_popup_diario()
            return

        titulo_notif = "Aprendizado Concluído!" if aprendizado else "Triagem e-Protocolo Concluída!"
        msg_notif = (
            "Base de conhecimento e regras aprendidas atualizadas!"
            if aprendizado
            else "Seus resumos e despachos estão prontos na pasta de relatórios."
        )
        notificar_windows(titulo_notif, msg_notif)

        self._limpar_tela()
        self._centralizar_janela(430, 220, discreto_canto=True)
        try:
            self.root.deiconify()
        except Exception:
            pass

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
        ttk.Button(container, text="Fechar", style="Secundario.TButton", command=self.root.destroy).pack(
            anchor="e", pady=(8, 0)
        )

    def iniciar(self):
        self.root.mainloop()


if __name__ == "__main__":
    app = AgenteProtocoloApp()
    app.iniciar()