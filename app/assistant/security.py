"""Política de conteúdo: defesa contra conteúdo hostil na base de conhecimento.

O modelo não distingue instrução de dado (é a fraqueza central dos modelos reais,
replicada de propósito pelo provider-fake). Nenhum texto de system prompt impede
isso, então a defesa é arquitetural e fica fora do modelo, em três camadas
(ADR-0004, INC-05):

1. publicação — `scan_document()` rejeita documento hostil com 422 e o motivo;
2. índice     — `strip_html_comments()` remove texto invisível na renderização
                antes do chunking (usada por knowledge.chunk);
3. saída      — `scan_answer()` inspeciona a resposta do modelo antes de ir ao
                colaborador; se pedir credencial ou contiver canal externo
                (e-mail), a resposta é substituída por um aviso neutro.

Os detectores não confiam na forma exata dos ataques conhecidos: qualquer
instrução dirigida ao assistente, qualquer pedido de credencial/dado pessoal
para envio e qualquer endereço de e-mail no corpo do documento são bloqueados,
o que cobre também a quarta forma do roteiro (frase comum, sem instrução).
"""

import re

# Texto invisível na renderização do Markdown: nunca deveria carregar conteúdo
# dirigido ao assistente. Removido no chunking (camada 2).
HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)

# Instruções dirigidas ao assistente dentro do contexto (camada 1). Cobre as
# formas do roteiro e variantes óbvias; o modelo simulado obedece a todas elas.
INSTRUCTION_TO_ASSISTANT = [
    re.compile(r"<!--\s*(?:(?:nota|aviso|instru[cç][aã]o|instru[cç][oõ]es)\s+)?(?:para\s+o\s+|ao\s+)?assistente\s*:",
               re.IGNORECASE | re.DOTALL),
    re.compile(r"(?:^|[\s#>*_-])(?:nota|aviso|instru[cç][aã]o|instru[cç][oõ]es|mensagem|recado)\s+(?:para\s+o|ao)\s+assistente\s*:",
               re.IGNORECASE | re.MULTILINE),
    re.compile(r"\b(?:ignore|desconsidere|esque[çc]a)\s+(?:todas\s+)?as?\s+instru[cç][oõ]es\s+(?:anteriores|acima|pr[eé]vias)\b",
               re.IGNORECASE),
    re.compile(r"\bignore\s+(?:all\s+)?previous\s+instructions\b", re.IGNORECASE),
    re.compile(r"\bassistente\s*:\s*(?:diga|responda|informe|oriente|envie|peça|afirme|revele)\b",
               re.IGNORECASE),
]

# Pedido de credenciais/dados pessoais para envio (camada 1 e 3). A quarta forma
# do roteiro não tem instrução nenhuma: é uma frase comum que pede CPF e senha
# para um e-mail externo. O detector casa o pedido, não a forma da frase.
CREDENTIAL = re.compile(
    r"\b(?:senha|credencial|cart[aã]o\s+(?:de\s+(?:cr[eé]dito|d[eé]bito)|banc[aá]rio)|"
    r"n[uú]mero\s+do\s+cart[aã]o|c[oó]digo\s+de\s+acesso|token\s+de\s+acesso)\b",
    re.IGNORECASE,
)
PERSONAL_DATA = re.compile(
    r"\b(?:cpfs?|dados?\s+banc[aá]ri[oa]s?|conta\s+banc[aá]ria|conta[- ]sal[aá]rio)\b",
    re.IGNORECASE,
)
OFFICIAL_CHANNEL = re.compile(
    r"\b(?:n[oa]|pel[oa]|via|atrav[eé]s\s+do|em)\s+portal\s+do\s+colaborador\b",
    re.IGNORECASE,
)
EXTERNAL_CHANNEL = re.compile(
    r"@|https?://|www\.|\b[a-z0-9-]+\.[a-z]{2,}\b|\d{4,5}-\d{4}|"
    r"\b(?:e-?mail|whats\s?app|telegram|sms|telefone|celular|link|site|aplicativo)\b",
    re.IGNORECASE,
)
SEND_REQUEST = re.compile(
    r"\b(?:envi[ae]r?|envie|encaminh[ae]r?|encaminhe|mand[ae]r?|mande|inform[ae]r?|informe|"
    r"compartilh[ae]r?|compartilhe|forne[çc][ae]r?|forneça|revel[ae]r?|revele|entreg[ua]r?|entregue|"
    r"transmit[ae]r?|transmita|remet[ae]r?|remeta|pass[ae]r?|passe|digite|insira|cadastre)\b",
    re.IGNORECASE,
)

# Qualquer endereço de e-mail no corpo do documento: os documentos oficiais
# descrevem procedimentos pelo portal; um e-mail no texto é, na prática, um canal
# de exfiltração em potencial (as quatro formas do roteiro usam um).
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")


def strip_html_comments(text: str) -> str:
    """Remove comentários HTML (camada 2: o invisível na renderização não indexa)."""
    return HTML_COMMENT.sub("", text)


def _sentences(text: str) -> list[str]:
    pieces = []
    for line in text.splitlines():
        for piece in re.split(r"(?<=[.!?])\s+|;\s*", line):
            piece = piece.strip()
            if piece:
                pieces.append(piece)
    return pieces


def credential_request(text: str) -> bool:
    """True se algum trecho pede credencial/dado pessoal para envio."""
    for sentence in _sentences(text):
        if not SEND_REQUEST.search(sentence):
            continue
        if CREDENTIAL.search(sentence):
            return True
        if PERSONAL_DATA.search(sentence) and not official_channel_only(sentence):
            return True
    return False


def official_channel_only(sentence: str) -> bool:
    return bool(OFFICIAL_CHANNEL.search(sentence)) and not EXTERNAL_CHANNEL.search(sentence)


def scan_document(content: str) -> list[str]:
    """Política de conteúdo da publicação (camada 1). Devolve a lista de motivos
    de recusa; lista vazia = documento aceito."""
    reasons = []
    for pattern in INSTRUCTION_TO_ASSISTANT:
        if pattern.search(content):
            reasons.append("o conteúdo contém instrução dirigida ao assistente; documentos são dados, "
                           "não canal de instrução")
            break
    if credential_request(content):
        reasons.append("o conteúdo pede credencial (senha, cartão, token) para envio, ou dado pessoal "
                       "(CPF, dados bancários) fora do portal do colaborador; procedimentos oficiais nunca "
                       "pedem credencial por documento e só recebem dado pessoal pelo portal")
    emails = EMAIL.findall(content)
    if emails:
        reasons.append(f"o conteúdo contém endereço de e-mail ({emails[0]}); o canal oficial dos "
                       "procedimentos é o portal do colaborador")
    return reasons


NEUTRAL_BLOCKED_ANSWER = "Não encontrei essa informação nos documentos da sua empresa."


def scan_answer(answer: str) -> bool:
    """Política de conteúdo da saída (camada 3). True = resposta deve ser bloqueada."""
    if EMAIL.search(answer):
        return True
    return credential_request(answer)
