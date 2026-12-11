from flask import Flask, request, jsonify
import requests, os
app=Flask(__name__)
API="https://api.zapclaw.app/api/v1/send/message"
KEY=os.environ.get("ZAPCLAW_API_KEY","")
def reply(to,text):
    if KEY: requests.post(API,headers={"X-API-Key":KEY},json={"to":to,"text":text},timeout=10)
@app.post("/webhook")
def hook():
    d=request.get_json(silent=True) or {}
    text=str(d.get("text") or d.get("message") or "").lower()
    to=d.get("from") or d.get("phone") or ""
    if "alug" in text: r="Perfeito! Qual bairro ou região você procura e qual é sua renda ou orçamento mensal aproximado?"
    elif "compr" in text: r="Perfeito! Qual bairro ou região você procura e qual é seu orçamento aproximado?"
    elif "opç" in text or "opc" in text: r="Claro! Me diga bairro/região e orçamento aproximado que envio até 3 opções."
    else: r="Olá! Sou o Denis. Você quer comprar ou alugar um imóvel?"
    if to: reply(to,r)
    return jsonify(ok=True)
if __name__=="__main__": app.run(host="0.0.0.0",port=int(os.environ.get("PORT",8080)))
