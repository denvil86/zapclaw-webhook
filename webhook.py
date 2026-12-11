from flask import Flask, request, jsonify
import requests, os, json, re, threading

app = Flask(__name__)
API = "https://api.zapclaw.app/api/v1/send/text"
KEY = os.environ.get("ZAPCLAW_API_KEY", "")
FROM_ENV = os.environ.get("ZAPCLAW_FROM", "")

# Estado da conversa em memoria, por numero do cliente.
# Reinicia quando o servico reinicia/deploya.
# Numero novo: primeira mensagem sempre recebe a saudacao.
# Depois, so segue o fluxo se a resposta tiver palavra-chave
# imobiliaria; sem ela, silencio total (coexistencia).
# Se o Denis enviar manualmente (message.echo do app/Web ou
# message.sent do painel/Inbox), o automatico desliga p/ o numero.
CONVERSAS = {}
LOCK = threading.Lock()
PALAVRAS_CHAVE = re.compile(r"\b(comprar|comprando|compra|alugar|alugando|aluguel|imóvel|imovel|imóveis|imoveis|apartamento|apartamentos|casa|casas|terreno|terrenos)\b")
SAUDACAO = "Olá! Sou o Denis Vilante. Como posso lhe ajudar?"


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
    # BR: message.echo/sent traz data.to sem o 9o digito;
    # message.received traz com o 9o digito. Unifica a chave.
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
    # Mensagem enviada pelo proprio Denis: message.echo (app/Web),
    # message.sent (painel/Inbox/Chatwoot/agente; nao inclui envios
    # pela nossa chave de API), ou formatos outgoing/fromMe.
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
        direction = str(node.get("direction") or "").lower()
        if direction in ("outgoing", "outbound", "sent"):
            outgoing = True
    if not (outgoing or from_me):
        return ""
    recipient = canonical_phone(find_value(payload, ["to", "recipient", "recipient_id", "wa_id", "phone", "chatId"]))
    if recipient and recipient != canonical_phone(business_number(payload)):
        return recipient
    return ""


def extract_intent(text):
    if "alug" in text:
        return "alugar"
    if "compr" in text:
        return "comprar"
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


def new_state():
    return {"ativado": False, "saudado": False, "desligado_manual": False, "intent": "", "bairro": "", "orcamento": "", "resumo_enviado": False, "humano": False, "encerrado": False, "perguntas": {}}


def stage_of(state):
    if state["humano"] or state["encerrado"]:
        return "encerrado"
    if state["resumo_enviado"]:
        return "resumo"
    if not state["intent"]:
        return "intent"
    if not state["bairro"]:
        return "bairro"
    if not state["orcamento"]:
        return "orcamento"
    return "resumo"


def ask(state, stage, first, again):
    count = state["perguntas"].get(stage, 0)
    state["perguntas"][stage] = count + 1
    return first if count == 0 else again


def store_extracted(state, text):
    intent = extract_intent(text)
    if intent:
        state["intent"] = intent
    budget = extract_budget(text)
    if budget:
        state["orcamento"] = budget
    bairro = extract_bairro(text)
    if bairro:
        state["bairro"] = bairro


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
            log("CONVERSA SAUDACAO INICIAL para", number, json.dumps(state, ensure_ascii=False))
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
            return SAUDACAO
        intent = extract_intent(text)
        if intent and state["resumo_enviado"] and intent != state["intent"]:
            state = new_state()
            state["ativado"] = True
            state["saudado"] = True
            state["intent"] = intent
            CONVERSAS[number] = state
            stage_before = "bairro"
        elif intent:
            state["intent"] = intent
        budget = extract_budget(text)
        if budget:
            state["orcamento"] = budget
        bairro = extract_bairro(text)
        if bairro:
            state["bairro"] = bairro
        elif stage_before == "bairro" and not state["bairro"]:
            candidate = re.sub(r"r\$|\d[\d.,]*|\b(?:mil|quero|alugar|comprar|um|uma|imóvel|imovel|casa|apartamento)\b", " ", text)
            candidate = clean_bairro(candidate)
            if candidate and candidate.lower() not in ("oi", "olá", "ola", "bom dia", "boa tarde", "boa noite"):
                state["bairro"] = candidate
        log("CONVERSA ESTADO:", json.dumps({"numero": number, **state}, ensure_ascii=False))
        if state["humano"]:
            return None
        if any(word in text for word in ("humano", "atendente", "falar com uma pessoa", "corretor")):
            state["humano"] = True
            return "Perfeito! Vou te passar para atendimento humano, já com o que você me informou. Só um instante."
        if state["resumo_enviado"]:
            if text.startswith(("não", "nao")):
                state["encerrado"] = True
                return "Sem problema! Fico por aqui. Se quiser, é só chamar."
            return None
        if not state["intent"]:
            return ask(state, "intent", "Você quer comprar ou alugar um imóvel?", "Só para eu te ajudar certo: é para comprar ou para alugar?")
        if not state["bairro"]:
            return ask(state, "bairro", f"Perfeito, {state['intent']}! Qual bairro ou região você procura?", "E qual bairro ou região você prefere?")
        if not state["orcamento"]:
            if state["intent"] == "alugar":
                return ask(state, "orcamento", f"Ótimo, {state['bairro']}! Qual é sua renda ou orçamento mensal aproximado?", "Pode me passar um valor aproximado por mês? Por exemplo: R$ 2.000.")
            return ask(state, "orcamento", f"Ótimo, {state['bairro']}! Qual é seu orçamento aproximado para comprar?", "Pode me passar um valor aproximado? Por exemplo: R$ 300 mil.")
        state["resumo_enviado"] = True
        label = "renda/orçamento mensal" if state["intent"] == "alugar" else "orçamento"
        return (f"Perfeito, registrei: você quer {state['intent']}, bairro/região: {state['bairro']}, "
                f"{label} aproximado: {state['orcamento']}. Vou fazer as buscas e já retorno com opções para você.")


def reply(business_from, to, text):
    if not KEY:
        log("ZAPCLAW_API_KEY ausente; resposta nao enviada para", to)
        return
    body = {"from": business_from, "to": to, "text": text}
    log("ZapClaw API envio:", json.dumps(body, ensure_ascii=False))
    try:
        resp = requests.post(API, headers={"X-API-Key": KEY}, json=body, timeout=10)
        log("ZapClaw API resposta:", resp.status_code, resp.text[:1000])
    except Exception as exc:
        log("ZapClaw API erro:", repr(exc))


@app.get("/")
def health():
    return jsonify(ok=True)


@app.post("/webhook")
def hook():
    payload = request.get_json(silent=True)
    if payload is None:
        payload = request.form.to_dict() or {"raw": request.get_data(as_text=True)}
    log("WEBHOOK PAYLOAD:", json.dumps(payload, ensure_ascii=False, default=str)[:4000])
    recipient = outgoing_recipient(payload)
    if recipient:
        with LOCK:
            state = CONVERSAS.setdefault(recipient, new_state())
            state["desligado_manual"] = True
            state["humano"] = True
            state["saudado"] = True
            state["ativado"] = False
        log("AUTOMATICO DESLIGADO (mensagem manual do Denis) para", recipient)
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
    else:
        log("WEBHOOK SEM RESPOSTA: remetente ou texto nao encontrado")
    return jsonify(ok=True)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8080)))
