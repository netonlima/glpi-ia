/* Assistente IA no GLPI: botão flutuante de chat e, dentro de um chamado, botão de sugestão.
   Tudo passa pelo ajax do plugin (mesma origem), que confere o login e repassa para a máquina da IA. */
(function () {
  "use strict";
  if (window.__assistenteIA || window.self !== window.top) return;  // uma vez, e não dentro de iframes do GLPI
  window.__assistenteIA = true;

  const RAIZ = (window.CFG_GLPI && CFG_GLPI.root_doc) || "";
  const AJAX = RAIZ + "/plugins/assistenteia/ajax/ia.php";
  const params = new URLSearchParams(location.search);
  const NO_CHAMADO = /\/front\/ticket\.form\.php$/.test(location.pathname) && Number(params.get("id")) > 0;
  const CHAMADO = NO_CHAMADO ? Number(params.get("id")) : null;

  // ---------- utilitários ----------
  function token() {
    if (typeof getAjaxCsrfToken === "function") return getAjaxCsrfToken();
    const meta = document.querySelector('meta[property="glpi:csrf_token"]');
    return meta ? meta.getAttribute("content") : "";
  }
  async function chamar(acao, dados) {
    return fetch(AJAX + "?acao=" + encodeURIComponent(acao), {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-Glpi-Csrf-Token": token(),
                 "X-Requested-With": "XMLHttpRequest" },
      body: JSON.stringify(dados || {}),
    });
  }
  async function chamarJson(acao, dados) {
    const r = await chamar(acao, dados);
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.erro || "HTTP " + r.status);
    return j;
  }
  function escapar(s) {
    return String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }
  function renderizar(texto) {
    return escapar(texto)
      .replace(/^#{1,4}\s+(.+)$/gm, "<strong>$1</strong>")
      .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
      .replace(/^\s*[-*]\s+/gm, "• ")
      .replace(/(^|[^\w&])#(\d{1,7})\b/g,
        (m, a, id) => `${a}<a href="${RAIZ}/front/ticket.form.php?id=${id}" target="_blank">#${id}</a>`)
      .replace(/\bKB\s?(\d{1,7})\b/g,
        (m, id) => `<a href="${RAIZ}/front/knowbaseitem.form.php?id=${id}" target="_blank">KB ${id}</a>`);
  }
  function listaFontes(fontes) {
    if (!fontes || !fontes.length) return "";
    const itens = fontes.map((f) => {
      const nome = `${escapar(f.referencia)} · ${escapar(f.titulo)}`;
      // só links absolutos (GLPI, Drive); os da página da IA não abrem de fora da rede
      return `<li>${/^https?:\/\//.test(f.link || "") ? `<a href="${escapar(f.link)}" target="_blank">${nome}</a>` : nome}</li>`;
    }).join("");
    return `<details class="iaglpi-fontes"><summary>Referências consultadas (${fontes.length})</summary><ul>${itens}</ul></details>`;
  }

  // Lê a resposta em partes: 1ª linha = JSON (fontes...), o resto = texto da IA
  async function lerEmPartes(resp, aoCabecalho, aoTexto) {
    if (!resp.ok) {
      const j = await resp.json().catch(() => ({}));
      throw new Error(j.erro || "HTTP " + resp.status);
    }
    const leitor = resp.body.getReader(), dec = new TextDecoder();
    let buffer = "", cabecalho = null;
    for (;;) {
      const { done, value } = await leitor.read();
      if (done) break;
      buffer += dec.decode(value, { stream: true });
      if (cabecalho === null) {
        buffer = buffer.replace(/^\s+/, "");  // ignora linhas em branco antes do cabeçalho
        const fim = buffer.indexOf("\n");
        if (fim < 0) continue;
        const linha = buffer.slice(0, fim);
        try { cabecalho = JSON.parse(linha); }
        catch (e) { throw new Error("resposta inesperada do servidor: " + linha.slice(0, 200)); }
        buffer = buffer.slice(fim + 1);
        // o plugin repassa o erro da IA (ou "IA inacessível") como 1ª linha
        if (cabecalho.erro) throw new Error(cabecalho.erro);
        aoCabecalho(cabecalho);
      }
      aoTexto(buffer);
    }
    if (cabecalho === null) {
      let erro = null;
      try { erro = JSON.parse(buffer).erro; } catch (e) { /* não era JSON */ }
      throw new Error(erro || "resposta vazia da IA");
    }
    return { cabecalho, texto: buffer.trim() };
  }

  // 👍/👎 (mesma página de Avaliações da IA)
  function barraAvaliacao(alvo, conversa, fontes, modo) {
    const barra = document.createElement("div");
    barra.className = "iaglpi-avaliar";
    barra.innerHTML = 'Ajudou? <button type="button" data-n="1" title="Ajudou">👍</button>' +
                      '<button type="button" data-n="-1" title="Não ajudou">👎</button><span></span>';
    alvo.appendChild(barra);
    const estado = barra.querySelector("span");
    let id = null, painel = null;
    async function enviar(dados) {
      const j = await chamarJson("avaliar", id ? { id, ...dados } : { ...dados, mensagens: conversa, fontes, modo });
      id = j.id;
    }
    barra.querySelectorAll("button").forEach((b) => b.addEventListener("click", async () => {
      const nota = Number(b.dataset.n);
      try { await enviar({ nota }); } catch (e) { estado.textContent = " " + e.message; return; }
      barra.querySelectorAll("button").forEach((x) => x.classList.toggle("marcado", x === b));
      estado.textContent = nota === 1 ? " Obrigado!" : "";
      if (nota === -1 && !painel) {
        painel = document.createElement("div");
        painel.className = "iaglpi-correcao";
        painel.innerHTML = `<textarea placeholder="O que estava errado? Se souber, escreva a resposta certa (opcional)."></textarea>
          <button type="button" class="iaglpi-primario">Enviar correção</button>`;
        alvo.appendChild(painel);
        painel.querySelector("button").addEventListener("click", async (ev) => {
          const texto = painel.querySelector("textarea").value.trim();
          if (!texto) return;
          ev.target.disabled = true;
          try {
            await enviar({ nota: -1, correcao: texto });
            painel.innerHTML = '<div class="iaglpi-ok">Correção enviada para revisão. Obrigado!</div>';
          } catch (e) { ev.target.disabled = false; estado.textContent = " " + e.message; }
        });
      } else if (nota === 1 && painel) { painel.remove(); painel = null; }
    }));
  }

  // ---------- só técnicos (interface padrão) e com o plugin configurado ----------
  function iniciar() {
    chamarJson("estado").then((j) => {
      if (!j.ativo) return;
      montar();
      if (j.lembrete_solucao !== false) instalarLembrete(Number(j.lembrete_minimo ?? 20));
    }).catch(() => {});
  }

  // ---------- lembrete de solução bem escrita ----------
  // Ao gravar uma solução vazia de conteúdo ("resolvido", "ok", "feito"), pergunta se o técnico quer
  // detalhar. É só um aviso: OK grava assim mesmo. A IA e os colegas aprendem com essas soluções.
  const GENERICAS = new Set(("resolvido resolvida resolvidos solucionado solucionada solucao ok okay feito feita " +
    "realizado realizada concluido concluida finalizado finalizada atendido atendida pronto pronta ajustado " +
    "ajustada corrigido corrigida testado testada validado validada efetuado efetuada encerrado encerrada fechado " +
    "fechada sucesso conforme solicitado solicitada solicitacao chamado problema demanda caso usuario usuaria " +
    "cliente orientado orientada verificado verificada tudo certo funcionando normal normalmente " +
    "o a os as e de do da dos das com sem ja foi foram esta estao em no na para por pelo pela ao um uma").split(" "));
  function normalizar(texto) {
    return texto.toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "")
      .replace(/[^a-z0-9]+/g, " ").trim();
  }
  function solucaoPobre(texto, minimo) {
    const limpo = normalizar(texto);
    if (limpo.replace(/ /g, "").length < minimo) return true;
    const palavras = limpo.split(" ");
    return palavras.length <= 12 && palavras.every((p) => GENERICAS.has(p));
  }
  function textoDaSolucao(form) {
    const area = form.querySelector('textarea[name="content"]');
    if (!area) return null;
    const editor = window.tinymce && area.id && window.tinymce.get(area.id);
    if (editor) return editor.getContent({ format: "text" });
    const div = document.createElement("div");
    div.innerHTML = area.value;  // o campo pode guardar HTML
    return div.textContent || "";
  }
  function instalarLembrete(minimo) {
    const ehSolucao = (form) => form && /itilsolution\.form\.php/i.test(form.getAttribute("action") || "");
    function conferir(ev, form) {
      if (!ehSolucao(form) || form.__iaLembreteOk) return;
      const texto = textoDaSolucao(form);
      if (texto === null || !texto.trim() || !solucaoPobre(texto, minimo)) return;  // vazio: o GLPI já trata
      const gravar = window.confirm(
        "💡 Essa solução está bem curta.\n\n" +
        "Descrever o que foi feito (causa, o que foi ajustado, onde) ajuda os colegas e a IA a " +
        "resolver casos parecidos no futuro.\n\n" +
        "Cancelar = voltar e completar a solução\nOK = gravar assim mesmo");
      if (gravar) {
        form.__iaLembreteOk = true;  // não pergunta de novo no mesmo envio
        setTimeout(() => { form.__iaLembreteOk = false; }, 3000);
      } else {
        ev.preventDefault();
        ev.stopImmediatePropagation();
      }
    }
    // clique no botão de gravar (antes do GLPI) e, por garantia, o envio do formulário
    document.addEventListener("click", (ev) => {
      const botao = ev.target.closest && ev.target.closest('button[type="submit"], input[type="submit"], button:not([type])');
      if (botao && botao.form) conferir(ev, botao.form);
    }, true);
    document.addEventListener("submit", (ev) => conferir(ev, ev.target), true);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", iniciar);
  else iniciar();

  function montar() {
  // ---------- montagem da janela ----------
  const raiz = document.createElement("div");
  raiz.id = "iaglpi";
  raiz.innerHTML = `
    <div class="iaglpi-botoes">
      ${NO_CHAMADO ? '<button type="button" class="iaglpi-flutuante iaglpi-sugestao-btn" title="Sugestão da IA para este chamado">💡</button>' : ""}
      <button type="button" class="iaglpi-flutuante iaglpi-chat-btn" title="Conversar com a IA">💬</button>
    </div>
    <div class="iaglpi-janela" hidden>
      <div class="iaglpi-topo">
        <div class="iaglpi-abas">
          ${NO_CHAMADO ? `<button type="button" data-aba="sugestao">💡 Sugestão #${CHAMADO}</button>` : ""}
          <button type="button" data-aba="chat">💬 Chat</button>
        </div>
        <button type="button" class="iaglpi-fechar" title="Fechar">✕</button>
      </div>
      ${NO_CHAMADO ? `<div class="iaglpi-aba" data-aba="sugestao">
        <div class="iaglpi-rolagem"><div class="iaglpi-sugestao"></div></div>
        <div class="iaglpi-rodape iaglpi-acoes-sugestao" hidden>
          <button type="button" class="iaglpi-primario" data-acao="acompanhamento">Adicionar como acompanhamento privado</button>
          <button type="button" data-acao="copiar">Copiar</button>
          <button type="button" data-acao="refazer">Gerar de novo</button>
        </div>
      </div>` : ""}
      <div class="iaglpi-aba" data-aba="chat">
        <div class="iaglpi-rolagem"><div class="iaglpi-conversa"><div class="iaglpi-vazio">
          Descreva o problema como se estivesse falando com um colega.${NO_CHAMADO ? `<br>A IA já sabe que você está no chamado #${CHAMADO}: pergunte, por exemplo, "o que já foi feito nesse chamado?".` : ""}
        </div></div></div>
        <form class="iaglpi-rodape iaglpi-form">
          <textarea rows="2" placeholder="Escreva sua pergunta (Enter envia, Shift+Enter quebra linha)"></textarea>
          <div class="iaglpi-linha">
            ${NO_CHAMADO ? `<label><input type="checkbox" class="iaglpi-usar-chamado" checked> usar o chamado #${CHAMADO}</label>` : "<span></span>"}
            <span><button type="button" class="iaglpi-nova">Nova conversa</button>
            <button type="submit" class="iaglpi-primario">Enviar</button></span>
          </div>
        </form>
      </div>
    </div>`;
  document.body.appendChild(raiz);

  const janela = raiz.querySelector(".iaglpi-janela");
  function abrir(aba) {
    janela.hidden = false;
    raiz.querySelectorAll(".iaglpi-abas button").forEach((b) => b.classList.toggle("ativa", b.dataset.aba === aba));
    raiz.querySelectorAll(".iaglpi-aba").forEach((d) => { d.hidden = d.dataset.aba !== aba; });
    if (aba === "chat") raiz.querySelector(".iaglpi-form textarea").focus();
    if (aba === "sugestao" && !sugestaoFeita) gerarSugestao();
  }
  raiz.querySelector(".iaglpi-chat-btn").addEventListener("click", () => abrir("chat"));
  raiz.querySelector(".iaglpi-sugestao-btn")?.addEventListener("click", () => abrir("sugestao"));
  raiz.querySelector(".iaglpi-fechar").addEventListener("click", () => { janela.hidden = true; });
  raiz.querySelectorAll(".iaglpi-abas button").forEach((b) => b.addEventListener("click", () => abrir(b.dataset.aba)));

  // ---------- sugestão para o chamado ----------
  let sugestaoFeita = false, sugestaoTexto = "", gerando = false;
  async function gerarSugestao() {
    if (gerando) return;
    gerando = true; sugestaoFeita = true; sugestaoTexto = "";
    const caixa = raiz.querySelector(".iaglpi-sugestao");
    const acoes = raiz.querySelector(".iaglpi-acoes-sugestao");
    acoes.hidden = true;
    caixa.innerHTML = '<div class="iaglpi-categoria" hidden></div>' +
      '<div class="iaglpi-texto iaglpi-carregando">Lendo o chamado e procurando casos parecidos…</div>';
    const texto = caixa.querySelector(".iaglpi-texto");
    sugerirCategoria(caixa.querySelector(".iaglpi-categoria"));  // em paralelo; se falhar, só não aparece
    try {
      const { cabecalho, texto: final } = await lerEmPartes(await chamar("sugestao", { chamado: CHAMADO }),
        () => {}, (t) => { if (t) { texto.classList.remove("iaglpi-carregando"); texto.innerHTML = renderizar(t); } });
      sugestaoTexto = final;
      if (!final) { texto.textContent = "A IA não retornou sugestão."; return; }
      caixa.insertAdjacentHTML("beforeend", listaFontes(cabecalho.fontes));
      barraAvaliacao(caixa, [{ role: "user", content: cabecalho.pergunta || `Sugestão para o chamado #${CHAMADO}` },
                             { role: "assistant", content: final }], cabecalho.fontes || [], "chamados");
      acoes.hidden = false;
    } catch (e) {
      texto.classList.remove("iaglpi-carregando");
      texto.textContent = "Não foi possível gerar a sugestão: " + e.message;
      sugestaoFeita = false;
    } finally { gerando = false; }
  }
  // ---------- sugestão de categoria e tipo (o técnico decide; nada é aplicado sozinho) ----------
  async function sugerirCategoria(alvo) {
    let j;
    try { j = await chamarJson("categoria", { chamado: CHAMADO }); } catch (e) { return; }
    if (!j.sugerir || !alvo.isConnected) return;
    const nome = `<b>${escapar(j.categoria.nome)}</b> · <b>${escapar(j.tipo.nome)}</b>`;
    const conf = j.confianca === "alta" ? "confiança alta" : "confiança média: confira antes de aplicar";
    const votos = (j.votos || []).map((v) => escapar(v.categoria)).join("; ");
    alvo.hidden = false;
    if (j.igual) {
      alvo.innerHTML = `<span title="Mais votadas: ${votos}">🏷️ Categoria e tipo atuais conferem com os casos parecidos: ${nome}</span>`;
      return;
    }
    alvo.innerHTML = `<div title="Mais votadas pelos chamados parecidos: ${votos}">🏷️ Categoria sugerida: ${nome}
        <span class="iaglpi-dica">(${conf})</span></div>
      <div class="iaglpi-linha"><span class="iaglpi-erro"></span>
        ${j.pode_aplicar ? '<button type="button" class="iaglpi-primario" data-x="aplicar">Aplicar no chamado</button>' : ""}</div>`;
    alvo.querySelector('[data-x="aplicar"]')?.addEventListener("click", async (ev) => {
      ev.target.disabled = true;
      try {
        await chamarJson("aplicar_categoria", { chamado: CHAMADO, categoria: j.categoria.id, tipo: j.tipo.id });
        alvo.innerHTML = `<div class="iaglpi-ok">Categoria e tipo aplicados: ${nome}. Atualize a página do chamado para ver.</div>`;
      } catch (e) {
        ev.target.disabled = false;
        alvo.querySelector(".iaglpi-erro").textContent = e.message;
      }
    });
  }
  raiz.querySelector('[data-acao="refazer"]')?.addEventListener("click", gerarSugestao);
  raiz.querySelector('[data-acao="copiar"]')?.addEventListener("click", async (ev) => {
    try { await navigator.clipboard.writeText(sugestaoTexto.replace(/\*\*/g, "")); ev.target.textContent = "Copiado!"; }
    catch (e) { ev.target.textContent = "Não foi possível copiar"; }
    setTimeout(() => { ev.target.textContent = "Copiar"; }, 2000);
  });
  raiz.querySelector('[data-acao="acompanhamento"]')?.addEventListener("click", () => {
    const caixa = raiz.querySelector(".iaglpi-sugestao");
    if (caixa.querySelector(".iaglpi-editar")) return;
    const editor = document.createElement("div");
    editor.className = "iaglpi-editar";
    editor.innerHTML = `<div class="iaglpi-dica">Revise o texto antes de gravar. Ele entra como acompanhamento <b>privado</b>, em seu nome.</div>
      <textarea></textarea>
      <div class="iaglpi-linha"><span class="iaglpi-erro"></span><span>
        <button type="button" data-x="cancelar">Cancelar</button>
        <button type="button" class="iaglpi-primario" data-x="gravar">Gravar no chamado</button></span></div>`;
    editor.querySelector("textarea").value = sugestaoTexto.replace(/\*\*/g, "");
    caixa.appendChild(editor);
    editor.scrollIntoView({ block: "nearest" });
    editor.querySelector('[data-x="cancelar"]').addEventListener("click", () => editor.remove());
    editor.querySelector('[data-x="gravar"]').addEventListener("click", async (ev) => {
      ev.target.disabled = true;
      try {
        await chamarJson("acompanhamento", { chamado: CHAMADO, texto: editor.querySelector("textarea").value });
        editor.innerHTML = '<div class="iaglpi-ok">Acompanhamento privado gravado. Atualize a página do chamado para vê-lo.</div>';
      } catch (e) {
        ev.target.disabled = false;
        editor.querySelector(".iaglpi-erro").textContent = e.message;
      }
    });
  });

  // ---------- chat ----------
  const conversa = raiz.querySelector(".iaglpi-conversa");
  const form = raiz.querySelector(".iaglpi-form");
  const entrada = form.querySelector("textarea");
  const rolagemChat = raiz.querySelector('.iaglpi-aba[data-aba="chat"] .iaglpi-rolagem');
  let historico = [], ocupado = false;

  function balao(papel, html) {
    conversa.querySelector(".iaglpi-vazio")?.remove();
    const d = document.createElement("div");
    d.className = "iaglpi-msg iaglpi-" + papel;
    d.innerHTML = html;
    conversa.appendChild(d);
    rolagemChat.scrollTop = rolagemChat.scrollHeight;
    return d;
  }
  async function enviar(texto) {
    texto = texto.trim();
    if (!texto || ocupado) return;
    ocupado = true;
    balao("user", escapar(texto));
    historico.push({ role: "user", content: texto });
    const corpo = balao("ia", '<div class="iaglpi-texto iaglpi-carregando">Procurando no GLPI e escrevendo a resposta…</div>');
    const caixa = corpo.querySelector(".iaglpi-texto");
    const usarChamado = NO_CHAMADO && raiz.querySelector(".iaglpi-usar-chamado")?.checked;
    let final = "", cab = {};
    try {
      const r = await lerEmPartes(await chamar("conversar", { mensagens: historico, chamado: usarChamado ? CHAMADO : null }),
        () => {}, (t) => { if (t) { caixa.classList.remove("iaglpi-carregando"); caixa.innerHTML = renderizar(t); rolagemChat.scrollTop = rolagemChat.scrollHeight; } });
      final = r.texto; cab = r.cabecalho;
      if (!final) caixa.textContent = "A IA não retornou resposta.";
      corpo.insertAdjacentHTML("beforeend", listaFontes(cab.fontes));
    } catch (e) {
      caixa.classList.remove("iaglpi-carregando");
      caixa.textContent = "Não foi possível responder: " + e.message;
    }
    if (final) {
      historico.push({ role: "assistant", content: final });
      if (!final.includes("[Não foi possível gerar a resposta")) barraAvaliacao(corpo, historico.slice(), cab.fontes || [], cab.modo || "chamados");
    } else historico.pop();
    ocupado = false;
    entrada.focus();
  }
  form.addEventListener("submit", (ev) => { ev.preventDefault(); const t = entrada.value; entrada.value = ""; enviar(t); });
  entrada.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" && !ev.shiftKey) { ev.preventDefault(); form.requestSubmit(); }
  });
  raiz.querySelector(".iaglpi-nova").addEventListener("click", () => {
    if (ocupado) return;
    historico = [];
    conversa.innerHTML = '<div class="iaglpi-vazio">Nova conversa. Descreva o problema.</div>';
    entrada.focus();
  });
  }  // montar()
})();
