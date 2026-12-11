from flask import Flask, request, jsonify
import requests, os, json, re, threading, time

app = Flask(__name__)
API = "https://api.zapclaw.app/api/v1/send/text"
KEY = os.environ.get("ZAPCLAW_API_KEY", "")
FROM_ENV = os.environ.get("ZAPCLAW_FROM", "")
GEMINI_KEY = os.environ.get("GEMINI_API_KEY", "")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
CRM_WEBHOOK_URL = os.environ.get("CRM_WEBHOOK_URL", "")
CRM_SECRET = os.environ.get("CRM_SECRET", "")

# Conversa em memoria, por numero. Numero novo sempre recebe a
# saudacao; depois so segue com palavra-chave imobiliaria.
# Se o Denis enviar manualmente (message.echo/sent), desliga.
# Gemini humaniza as respostas; se falhar, usa as regras abaixo.
CONVERSAS = {}
ENVIADOS = {}  # numero -> [{id, texto, ts}] do proprio robo
LOCK = threading.Lock()
PALAVRAS_CHAVE = re.compile(r"\b(comprar|comprando|compra|vender|vendendo|venda|alugar|alugando|aluguel|locação|locacao|imóvel|imovel|imóveis|imoveis|apartamento|apartamentos|casa|casas|terreno|terrenos|visita|visitar|preço|preco|valor|bairro|condomínio|condominio|quarto|quartos|suíte|suite|quintal|financiamento|fgts|garantia|garantias|fiador|caução|caucao)\b")
PALAVRAS_CHAVE = re.compile(r"\b(comprar|comprando|compra|vender|vendendo|venda|alugar|alugando|aluguel|locação|locacao|imóvel|imovel|imóveis|imoveis|apartamento|apartamentos|casa|casas|terreno|terrenos|visita|visitar|preço|preco|valor|bairro|condomínio|condominio|quarto|quartos|suíte|suite|quintal|financiamento|fgts|garantia|garantias|fiador|caução|caucao)\b")
SAUDACAO = "Olá! Sou o Denis Vilante. Como posso lhe ajudar?"
TIPOS = [("apartamento", r"\b(apartamento|apto)\b"), ("casa", r"\bcasa\b"), ("terreno", r"\bterreno\b"), ("kitnet", r"\bkitnet\b"), ("studio", r"\bstudio\b"), ("sobrado", r"\bsobrado\b"), ("cobertura", r"\bcobertura\b")]
DETALHES = ["condomínio", "condominio", "casa térrea", "térrea", "terrea", "cachorro", "pet", "quintal", "garagem", "suíte", "suite", "piscina", "mobiliado", "varanda", "sacada", "elevador", "portaria", "academia", "churrasqueira"]
PROMPT_DENIS = """Você responde no WhatsApp como Denis Vilante, corretor de imóveis, em português brasileiro, de forma humanizada, calorosa e natural, como uma pessoa de verdade conversando.
Regras:
- Mensagens curtas de WhatsApp, no máximo 2 frases curtas, e UMA pergunta por vez.
- Use o nome da pessoa quando souber, sem repetir o nome em toda mensagem.
- Objetivo da conversa, nesta ordem, pulando o que já foi respondido: saber o nome; comprar ou alugar; tipo de imóvel (casa, apartamento, terreno...); bairro ou região; se outro lugar também serve; orçamento (ou renda/orçamento mensal no aluguel); detalhes livres importantes (condomínio, casa térrea, quintal pro cachorro, quartos etc.).
- Nunca repita uma pergunta já respondida. Aproveite tudo que a pessoa já disse.
- Não invente imóveis, preços, endereços ou disponibilidade. Não prometa imóvel específico.
- Não diga que é uma IA, robô ou assistente virtual. Não use listas, markdown, emojis em excesso (no máximo um, e raramente) nem texto formal de robô.
- Responda somente com a mensagem que será enviada ao cliente, sem aspas e sem explicações.
Dúvidas de compra/locação:
- Só explique documentos, caução, fiador, financiamento, FGTS, visita ou taxas SE o cliente perguntar. Nunca traga esses assuntos por conta própria nem faça aula longa.
- Quando perguntar, responda curto e simples (1 ou 2 frases), em linguagem geral, e em seguida volte para a próxima pergunta pendente da conversa, sem reiniciar o fluxo e sem repetir pergunta já respondida.
- Sem loop: se a dúvida já foi respondida e o cliente repetir, reconheça em poucas palavras e avance para a próxima etapa. Não responda a mesma dúvida várias vezes.
- Documentos: em geral pedem documento com foto, CPF e comprovantes de renda e residência; a lista exata varia por proprietário, imobiliária e banco, então diga que confirma a lista certinha do imóvel escolhido.
- Caução/fiador: são formas de garantia; também pode existir seguro fiança ou título de capitalização. Valor, aceitação e dispensa variam por imóvel e análise; nunca prometa dispensa nem valor exato.
- Financiamento/FGTS: depende de análise do banco, renda, entrada, valor e situação do imóvel e das regras do FGTS. Nunca prometa aprovação, taxa, prazo ou valor de parcela; diga que fazemos uma simulação/análise pra ver certinho.
- Visita: é agendada conforme disponibilidade do imóvel, proprietário ou inquilino; pergunte o melhor dia/horário somente se o cliente quiser visitar, sem confirmar horário que você não sabe.
- Taxas: podem existir condomínio, IPTU, transferência/ITBI, cartório e taxa de imobiliária, conforme contrato, município e imóvel. Não invente valores nem percentuais; diga que confirma os valores do imóvel escolhido.
- Se não souber ou depender do caso, seja honesto em uma frase: diga que verifica com os parceiros e retorna, e siga a conversa.
Fechamento:
- Quando tiver nome, comprar/alugar, tipo, bairro, outro lugar, orçamento e detalhes, faça um resumo natural e termine exatamente com: vou fazer as buscas e lhe retornar com opções"""


def log(*args):
    print(*args, flush=True)


def walk(obj):
    if isinstance(obj, dict):
        yield obj
        for value in obj.values():
            yield from walk(value)
    elif isinstance(obj, list):
        for item in obj:
            yield from walk(item)


def find_value(payload, keys):
    for key in keys:
        for node in walk(payload):
            value = node.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
            if isinstance(value, (int, float)):
                return str(value)
    return ""


def clean_phone(value):
    value = str(value or "").split("@")[0].split(":")[0]
    return re.sub(r"[^0-9]", "", value)


def canonical_phone(value):
    digits = clean_phone(value)
    if len(digits) == 13 and digits.startswith("55") and digits[4] == "9":
        digits = digits[:4] + digits[5:]
    return digits


def business_number(payload):
    if FROM_ENV:
        return clean_phone(FROM_ENV)
    for node in walk(payload):
        account = node.get("account")
        if isinstance(account, dict):
            number = clean_phone(account.get("display_phone_number"))
            if number:
                return number
    return clean_phone(find_value(payload, ["display_phone_number"]))


def is_status_event(payload):
    for node in walk(payload):
        for key in ("type", "event", "eventType", "event_type"):
            value = node.get(key)
            if isinstance(value, str) and "status" in value.lower():
                return True
        message = node.get("message")
        if isinstance(message, dict) and "status" in message:
            if not any(message.get(k) for k in ("text", "body", "content", "caption")):
                return True
    return False


def outgoing_recipient(payload):
    if not isinstance(payload, dict):
        return ""
    event = str(payload.get("event") or payload.get("type") or "").lower()
    sent_by = find_value(payload, ["sentBy", "sent_by", "origin"]).lower()
    if sent_by == "api":
        return ""
    from_me = False
    outgoing = event in ("message.echo", "message.sent", "message.outgoing")
    for node in walk(payload):
        for key in ("fromMe", "from_me"):
            if node.get(key) is True or str(node.get(key)).lower() == "true":
                from_me = True
        if str(node.get("direction") or "").lower() in ("outgoing", "outbound", "sent"):
            outgoing = True
    if not (outgoing or from_me):
        return ""
    recipient = canonical_phone(find_value(payload, ["to", "recipient", "recipient_id", "wa_id", "phone", "chatId"]))
    if recipient and recipient != canonical_phone(business_number(payload)):
        return recipient
    return ""


def normalize_text(value):
    return re.sub(r"\s+", " ", str(value or "").strip().lower())


def register_sent(number, text, message_id=""):
    number = canonical_phone(number)
    if not number or not text:
        return
    now = time.time()
    items = [i for i in ENVIADOS.get(number, []) if now - i["ts"] < 1800]
    items.append({"id": str(message_id or ""), "texto": normalize_text(text), "ts": now})
    ENVIADOS[number] = items[-20:]


def is_own_echo(payload, recipient):
    echo_text = normalize_text(find_value(payload, ["text", "body", "message", "content", "caption"]))
    echo_id = find_value(payload, ["message_id", "messageId", "wamid", "id"])
    now = time.time()
    for item in ENVIADOS.get(recipient, []):
        if now - item["ts"] > 1800:
            continue
        if echo_id and item["id"] and echo_id == item["id"]:
            return True
        if echo_text and echo_text == item["texto"]:
            return True
    return False


def extract_intent(text):
    if "alug" in text:
        return "alugar"
    if "compr" in text:
        return "comprar"
    return ""


def extract_tipo(text):
    for nome, pattern in TIPOS:
        if re.search(pattern, text):
            return nome
    return ""


def extract_nome(text):
    match = re.search(r"(?:meu nome é|meu nome e|me chamo|sou o|sou a|sou)\s+([a-zà-ÿ]+(?:\s+[a-zà-ÿ]+)?)", text)
    if match and match.group(1).split()[0] not in ("de", "do", "da", "um", "uma", "no", "na", "em", "para", "pra", "com", "sem", "denis", "sim", "não", "nao", "yes"):
        return match.group(1).title()
    return ""


def extract_budget(text):
    for match in re.finditer(r"(r\$\s*)?(\d{1,3}(?:\.\d{3})+(?:,\d{2})?|\d+(?:[.,]\d+)?)\s*(mil|k)?\b", text):
        raw = match.group(2).replace(".", "").replace(",", ".")
        try:
            value = float(raw)
        except ValueError:
            continue
        if match.group(3):
            value *= 1000
        if value >= 300 or match.group(1):
            return "R$ " + f"{value:,.0f}".replace(",", ".")
    return ""


def clean_bairro(candidate):
    candidate = re.split(r"\b(?:até|ate|por|com|quero|orçamento|orcamento|renda)\b|\d|,|\.|!|\?", candidate)[0]
    candidate = re.sub(r"\s+", " ", candidate).strip(" -")
    if len(candidate) < 2 or candidate in ("mente", "casa", "apartamento", "imovel", "imóvel"):
        return ""
    return candidate.title()


def extract_bairro(text):
    match = re.search(r"(?:bairro|região|regiao|zona)\s+(?:do\s+|da\s+|de\s+)?([a-zà-ÿ][a-zà-ÿ' -]{1,40})", text)
    if match:
        return clean_bairro(match.group(1))
    match = re.search(r"\b(?:no|na|em)\s+([a-zà-ÿ][a-zà-ÿ' -]{1,40})", text)
    if match and not match.group(1).startswith(("compr", "alug")):
        return clean_bairro(match.group(1))
    return ""


def extract_detalhes(text):
    found = []
    for item in DETALHES:
        if item in text and item not in found:
            found.append(item)
    match = re.search(r"(\d+)\s*quartos?", text)
    if match:
        found.append(match.group(1) + " quartos")
    return found


def new_state():
    return {"ativado": False, "saudado": False, "desligado_manual": False, "nome": "", "intent": "", "tipo": "", "bairro": "", "outro_lugar": "", "orcamento": "", "detalhes": [], "detalhes_perguntado": False, "resumo_enviado": False, "humano": False, "encerrado": False, "perguntas": {}, "historico": []}


def stage_of(state):
    if state["humano"] or state["encerrado"]:
        return "encerrado"
    if state["resumo_enviado"]:
        return "resumo"
    if not state["nome"]:
        return "nome"
    if not state["intent"]:
        return "intent"
    if not state["tipo"]:
        return "tipo"
    if not state["bairro"]:
        return "bairro"
    if not state["outro_lugar"]:
        return "outro_lugar"
    if not state["orcamento"]:
        return "orcamento"
    if not state["detalhes_perguntado"]:
        return "detalhes"
    return "resumo"


def ask(state, stage, first, again):
    count = state["perguntas"].get(stage, 0)
    state["perguntas"][stage] = count + 1
    return first if count == 0 else again


def store_extracted(state, text):
    nome = extract_nome(text)
    if nome:
        state["nome"] = nome.split()[0]
    intent = extract_intent(text)
    if intent:
        state["intent"] = intent
    tipo = extract_tipo(text)
    if tipo:
        state["tipo"] = tipo
    budget = extract_budget(text)
    if budget:
        state["orcamento"] = budget
    bairro = extract_bairro(text)
    if bairro and not state["bairro"]:
        state["bairro"] = bairro
    for detalhe in extract_detalhes(text):
        if detalhe not in state["detalhes"]:
            state["detalhes"].append(detalhe)


def remember(state, role, text):
    if text:
        state["historico"].append({"role": role, "text": text[:500]})
        state["historico"] = state["historico"][-16:]


def gemini_answer(state):
    if not GEMINI_KEY:
        log("Gemini sem GEMINI_API_KEY; usando regras")
        return ""
    conhecidos = {k: state[k] for k in ("nome", "intent", "tipo", "bairro", "outro_lugar", "orcamento", "detalhes") if state[k]}
    contexto = PROMPT_DENIS + "\n\nDados ja coletados (nao pergunte de novo): " + json.dumps(conhecidos, ensure_ascii=False) + "\nEtapa atual: " + stage_of(state)
    contents = [{"role": h["role"], "parts": [{"text": h["text"]}]} for h in state["historico"][-12:]]
    body = {"systemInstruction": {"parts": [{"text": contexto}]}, "contents": contents, "generationConfig": {"temperature": 0.7, "maxOutputTokens": 220}}
    try:
        resp = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent", headers={"x-goog-api-key": GEMINI_KEY, "Content-Type": "application/json"}, json=body, timeout=20)
        log("Gemini API resposta status:", resp.status_code)
        if resp.status_code != 200:
            log("Gemini API erro:", resp.text[:500])
            return ""
        data = resp.json()
        parts = data["candidates"][0]["content"]["parts"]
        answer = "".join(p.get("text", "") for p in parts).strip().strip('"')
        return answer[:700]
    except Exception as exc:
        log("Gemini API excecao:", repr(exc))
        return ""


def rule_answer(state, text):
    if state["resumo_enviado"]:
        return "Boa pergunta! Isso varia conforme o imóvel e a análise, mas eu confirmo certinho pra você antes de fechar, tá?"
    nome = state["nome"]
    if not state["nome"]:
        return ask(state, "nome", "Perfeito! Como posso te chamar?", "Me diz seu nome pra eu te atender melhor?")
    if not state["intent"]:
        return ask(state, "intent", f"Prazer, {nome}! Você procura pra comprar ou pra alugar?", f"{nome}, é pra comprar ou pra alugar?")
    if not state["tipo"]:
        return ask(state, "tipo", f"Boa, {nome}! Você pensa em casa, apartamento ou terreno?", "E o que você procura: casa, apartamento ou terreno?")
    if not state["bairro"]:
        return ask(state, "bairro", f"Entendi, {nome}. Tem algum bairro ou região em mente?", "Qual bairro ou região você prefere?")
    if not state["outro_lugar"]:
        return ask(state, "outro_lugar", f"{state['bairro']}, anotado. Outro lugar também serve, ou só por lá mesmo?", "Se aparecer algo bom em outro bairro, serve também?")
    if not state["orcamento"]:
        if state["intent"] == "alugar":
            return ask(state, "orcamento", f"Show, {nome}. E de orçamento por mês, mais ou menos quanto?", "Me passa um valor aproximado por mês? Tipo R$ 2.000.")
        return ask(state, "orcamento", f"Show, {nome}. E de orçamento, mais ou menos quanto você pensa em investir?", "Me passa um valor aproximado? Tipo R$ 300 mil.")
    if not state["detalhes_perguntado"]:
        state["detalhes_perguntado"] = True
        return f"Anotado, {nome}. Tem algum detalhe importante pra você? Tipo condomínio, casa térrea, quintal pro cachorro..."
    state["resumo_enviado"] = True
    detalhes = (" , com " + ", ".join(state["detalhes"][:4])) if state["detalhes"] else ""
    detalhes = detalhes.replace(" ,", ",")
    outro = f" ({state['outro_lugar']})" if state["outro_lugar"] and not state["outro_lugar"].startswith("só") else ""
    return (f"Fechou, {nome}: {state['tipo']} pra {state['intent']} em {state['bairro']}{outro}, "
            f"na faixa de {state['orcamento']}{detalhes}. "
            "vou fazer as buscas e lhe retornar com opções")


def next_answer(number, text_raw):
    text = text_raw.lower().strip()
    with LOCK:
        state = CONVERSAS.setdefault(number, new_state())
        if state["desligado_manual"]:
            log("CONVERSA DESLIGADA (Denis assumiu manualmente), silencio para", number)
            return None
        if not state["saudado"]:
            state["saudado"] = True
            store_extracted(state, text)
            remember(state, "user", text_raw)
            remember(state, "model", SAUDACAO)
            log("CONVERSA SAUDACAO INICIAL para", number)
            return SAUDACAO
        if not state["ativado"]:
            if not PALAVRAS_CHAVE.search(text):
                log("CONVERSA NAO ATIVADA (sem palavra-chave), silencio para", number)
                return None
            state["ativado"] = True
            log("CONVERSA ATIVADA por palavra-chave para", number)
        stage_before = stage_of(state)
        if any(word in text for word in ("reiniciar", "recomeçar", "recomecar", "nova busca", "novo atendimento")):
            state = new_state()
            state["saudado"] = True
            CONVERSAS[number] = state
            remember(state, "user", text_raw)
            remember(state, "model", SAUDACAO)
            return SAUDACAO
        intent = extract_intent(text)
        if intent and state["resumo_enviado"] and intent != state["intent"]:
            nome = state["nome"]
            state = new_state()
            state.update({"ativado": True, "saudado": True, "nome": nome, "intent": intent})
            CONVERSAS[number] = state
            stage_before = stage_of(state)
        store_extracted(state, text)
        if stage_before == "nome" and not state["nome"] and not PALAVRAS_CHAVE.search(text) and not extract_bairro(text) and not extract_tipo(text):
            candidate = re.sub(r"\b(?:quero|alugar|comprar|um|uma|imóvel|imovel|casa|apartamento|terreno)\b", " ", text).strip(" .,!?")
            words = [w for w in candidate.split() if w.isalpha()]
            if 1 <= len(words) <= 3 and words[0] not in ("oi", "olá", "ola", "bom", "boa", "no", "na", "em", "de", "do", "da", "para", "pra", "com", "sem", "denis", "sim", "não", "nao", "yes"):
                state["nome"] = words[0].title()
        elif stage_before == "bairro" and not state["bairro"]:
            candidate = re.sub(r"r\$|\d[\d.,]*|\b(?:mil|quero|alugar|comprar|um|uma|imóvel|imovel|casa|apartamento)\b", " ", text)
            candidate = clean_bairro(candidate)
            if candidate and candidate.lower() not in ("oi", "olá", "ola", "bom dia", "boa tarde", "boa noite"):
                state["bairro"] = candidate
        elif stage_before == "outro_lugar" and not state["outro_lugar"]:
            if text.startswith(("não", "nao", "só", "so ", "somente")) or "só esse" in text or "so esse" in text:
                state["outro_lugar"] = "só " + state["bairro"]
            elif any(word in text for word in ("sim", "serve", "também", "tambem", "pode", "aceito", "outro")):
                state["outro_lugar"] = "aceita outro lugar também"
            else:
                lugar = clean_bairro(text)
                state["outro_lugar"] = ("também aceita " + lugar) if lugar else "aceita outro lugar também"
        elif stage_before == "detalhes":
            state["detalhes_perguntado"] = True
            if not any(word in text for word in ("não", "nao", "nenhum", "tanto faz", "sem preferência", "sem preferencia")):
                livre = text_raw.strip()[:140]
                if livre and livre.lower() not in [d.lower() for d in state["detalhes"]]:
                    state["detalhes"].append(livre)
        log("CONVERSA ESTADO:", json.dumps({"numero": number, **{k: v for k, v in state.items() if k != "historico"}}, ensure_ascii=False))
        if state["humano"]:
            return None
        if any(word in text for word in ("humano", "atendente", "falar com uma pessoa", "corretor")):
            state["humano"] = True
            answer = "Claro! Já te passo pra atendimento humano, tá? Só um instante."
            remember(state, "user", text_raw)
            remember(state, "model", answer)
            return answer
        if state["resumo_enviado"] and "?" not in text and not any(word in text for word in ("documento", "caução", "caucao", "fiador", "financiamento", "fgts", "visita", "taxa", "garantia", "como funciona", "precisa")):
            if text.startswith(("não", "nao")):
                state["encerrado"] = True
                return "Sem problema! Fico por aqui, é só chamar."
            return None
        remember(state, "user", text_raw)
        etapa = stage_of(state)
        if etapa == "detalhes":
            state["detalhes_perguntado"] = True
        answer = gemini_answer(state)        
        if answer and resposta_invalida(answer):            
            log("Gemini resposta invalida bloqueada:", answer[:200])            
            answer = ""
        if answer:
            if etapa == "resumo":
                state["resumo_enviado"] = True
            remember(state, "model", answer)
            return answer
        log("Gemini indisponivel; fallback de regras para", number)
        if etapa == "detalhes":
            state["detalhes_perguntado"] = False
        answer = rule_answer(state, text)
        remember(state, "model", answer)
        return answer


def resposta_invalida(answer): 
    text = normalize_text(answer).strip(" .!?,;:") 
    english = ("i can", "let me", "please", "thank you", "sorry", "hello", "what is", "how can", "do you", "your name", "looking for") 
    return not text or text in ("no", "não", "nao", "yes", "hello", "hi", "thanks", "sorry") or sum(marker in text for marker in english) >= 2 or text.startswith(("no, i ", "yes, i ", "sorry,", "hello,", "hi,"))


def reply(business_from, to, text): 
    if resposta_invalida(text): 
        log("Resposta invalida bloqueada no envio:", repr(text)[:200]) 
        text = "Entendi! Me conta um pouco mais pra eu te ajudar melhor: você procura pra comprar ou pra alugar?" 
    if not KEY:
        log("ZAPCLAW_API_KEY ausente; resposta nao enviada para", to)
        return
    body = {"from": business_from, "to": to, "text": text}
    register_sent(to, text)
    log("ZapClaw API envio:", json.dumps(body, ensure_ascii=False))
    try:
        resp = requests.post(API, headers={"X-API-Key": KEY}, json=body, timeout=10)
        log("ZapClaw API resposta:", resp.status_code, resp.text[:1000])
        try:
            sent_data = resp.json()
            sent_id = find_value(sent_data, ["message_id", "messageId", "wamid", "id"])
            if sent_id:
                register_sent(to, text, sent_id)
        except Exception:
            pass
    except Exception as exc:
        log("ZapClaw API erro:", repr(exc))


def salvar_crm(numero, state, ultima_cliente, ultima_robo):
    # Salva o lead na planilha-CRM (Google Sheets via Apps Script) em
    # thread separada: nunca atrasa nem quebra a resposta ao cliente.
    try:
        if not (state.get("ativado") or state.get("resumo_enviado") or state.get("humano")):
            return
        if not CRM_WEBHOOK_URL or not CRM_SECRET:
            log("CRM nao configurado (CRM_WEBHOOK_URL/CRM_SECRET vazios); lead nao salvo")
            return
        snapshot = dict(state)
        snapshot["detalhes"] = list(state.get("detalhes") or [])
        if snapshot.get("humano") or snapshot.get("desligado_manual"):
            etapa = "Em atendimento"
        elif snapshot.get("resumo_enviado"):
            etapa = "Qualificado"
        elif snapshot.get("ativado"):
            etapa = "Qualificando"
        else:
            etapa = "Novo"
        mensagens = []
        if ultima_cliente:
            mensagens.append({"quem": "Cliente", "mensagem": ultima_cliente})
        if ultima_robo:
            mensagens.append({"quem": "Robô", "mensagem": ultima_robo})
        payload = {
            "token": CRM_SECRET,
            "acao": "upsert_lead",
            "lead": {
                "telefone": numero,
                "nome": snapshot.get("nome", ""),
                "interesse": snapshot.get("intent", ""),
                "tipo": snapshot.get("tipo", ""),
                "bairro": snapshot.get("bairro", ""),
                "outro_lugar": snapshot.get("outro_lugar", ""),
                "orcamento": snapshot.get("orcamento", ""),
                "detalhes": ", ".join(snapshot["detalhes"]),
                "etapa": etapa,
                "ultima_mensagem_cliente": ultima_cliente or "",
                "ultima_resposta_robo": ultima_robo or "",
                "automatico": "Desligado (manual)" if snapshot.get("desligado_manual") else "Ligado",
            },
            "mensagens": mensagens,
        }
        def enviar():
            try:
                resp = requests.post(CRM_WEBHOOK_URL, json=payload, timeout=8)
                log("CRM salvo:", resp.status_code)
            except Exception as exc:
                log("CRM erro ao salvar:", repr(exc)[:300])
        threading.Thread(target=enviar, daemon=True).start()
    except Exception as exc:
        log("CRM erro ao preparar:", repr(exc)[:300])


@app.get("/")
def health():
    return jsonify(ok=True, gemini=bool(GEMINI_KEY), model=GEMINI_MODEL)


@app.post("/webhook")
def hook():
    payload = request.get_json(silent=True)
    if payload is None:
        payload = request.form.to_dict() or {"raw": request.get_data(as_text=True)}
    log("WEBHOOK PAYLOAD:", json.dumps(payload, ensure_ascii=False, default=str)[:4000])
    recipient = outgoing_recipient(payload)
    if recipient and is_own_echo(payload, recipient):
        log("ECHO DO PROPRIO ROBO IGNORADO para", recipient)
        return jsonify(ok=True, ignored="own_echo")
    if recipient:
        with LOCK:
            state = CONVERSAS.setdefault(recipient, new_state())
            era_lead = bool(state["ativado"] or state["resumo_enviado"] or state["humano"])
            state["desligado_manual"] = True
            state["humano"] = True
            state["saudado"] = True
            state["ativado"] = False
        log("AUTOMATICO DESLIGADO (mensagem manual do Denis) para", recipient)
        if era_lead:
            salvar_crm(recipient, dict(state), "", "")
        return jsonify(ok=True, ignored="manual_outgoing")
    if is_status_event(payload):
        log("WEBHOOK IGNORADO: message.status")
        return jsonify(ok=True, ignored="message.status")
    text_raw = find_value(payload, ["text", "body", "message", "content", "caption"])
    to = canonical_phone(find_value(payload, ["from", "phone", "wa_id", "sender", "remoteJid", "chatId", "author"]))
    business_from = business_number(payload)
    log("WEBHOOK EXTRAIDO:", json.dumps({"business_from": business_from, "from": to, "text": text_raw}, ensure_ascii=False))
    if to and to == canonical_phone(business_from):
        log("WEBHOOK IGNORADO: remetente e o proprio numero comercial")
        return jsonify(ok=True, ignored="self")
    if to and text_raw:
        answer = next_answer(to, text_raw)
        if answer:
            reply(business_from, to, answer)
        else:
            log("CONVERSA SEM RESPOSTA AUTOMATICA para", to)
        with LOCK:
            snapshot_crm = dict(CONVERSAS.get(to) or {})
        salvar_crm(to, snapshot_crm, text_raw, answer or "")
    else:
        log("WEBHOOK SEM RESPOSTA: remetente ou texto nao encontrado")
    return jsonify(ok=True)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8080)))
