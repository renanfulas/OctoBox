"""Estrutura HTML e chamadas para ação dos e-mails da Curva."""

from __future__ import annotations

_STAFF_HTML_ESCAPE = (
    ('&', '&amp;'), ('<', '&lt;'), ('>', '&gt;'), ('"', '&quot;'), ("'", '&#39;'),
)


def _html_escape(value) -> str:
    """Escape minimo — duplicado de proposito de student_identity/public_workout_notifications.py
    (mesma razao: funcao de 3 linhas sem estado, import cross-app seria acoplamento a toa)."""
    text = '' if value is None else str(value)
    for raw, safe in _STAFF_HTML_ESCAPE:
        text = text.replace(raw, safe)
    return text


def _curva_email_shell(*, title: str, preheader: str, card_html: str, footer_text: str) -> str:
    """Esqueleto comum de todo e-mail de marca Curva — table-based,
    inline-style (compativel com Gmail/Outlook/Apple Mail), paleta
    oficial documentada em static/css/public_workouts/landing.css
    (--curva-bg #0a0e1a/--curva-surface #111827/--curva-accent #00e5ff/
    --curva-text #f3f6fb/--curva-muted #a4afc2/--curva-line #273044).

    `title`/`preheader` sao texto puro (escapados aqui); `card_html`/
    `footer_text` ja chegam prontos em HTML (o chamador e' quem decide
    o que precisa de escape ali dentro) — nao escapar de novo aqui.
    """
    safe_title = _html_escape(title)
    safe_preheader = _html_escape(preheader)
    return f"""\
<!doctype html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="x-apple-disable-message-reformatting">
<title>{safe_title}</title>
<style>
  @media (max-width: 620px) {{
    .container {{ width: 100% !important; padding: 24px 16px !important; }}
    .card {{ padding: 28px 22px !important; }}
    .h1 {{ font-size: 26px !important; line-height: 1.15 !important; }}
  }}
</style>
</head>
<body style="margin:0;padding:0;background:#0a0e1a;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,'Helvetica Neue',Arial,sans-serif;color:#f3f6fb;-webkit-font-smoothing:antialiased;">
  <span style="display:none !important;visibility:hidden;mso-hide:all;font-size:1px;color:#0a0e1a;line-height:1px;max-height:0;max-width:0;opacity:0;overflow:hidden;">
    {safe_preheader}
  </span>
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background:#0a0e1a;">
    <tr>
      <td align="center" style="padding:40px 16px;">
        <table role="presentation" width="600" cellpadding="0" cellspacing="0" border="0" class="container" style="width:600px;max-width:100%;">

          <!-- LOGO -->
          <tr>
            <td align="left" style="padding:0 8px 24px;">
              <span style="display:inline-block;font-weight:800;font-size:20px;letter-spacing:-0.04em;color:#f3f6fb;">
                Cur<span style="color:#00e5ff;">va</span>
              </span>
              <span style="display:inline-block;margin-left:6px;font-size:11px;letter-spacing:0.2em;text-transform:uppercase;color:#a4afc2;">
                TREINO &amp; NUTRIÇÃO
              </span>
            </td>
          </tr>

          <!-- HERO CARD -->
          <tr>
            <td class="card" style="background:#111827;border-radius:20px;padding:44px 40px;box-shadow:0 24px 60px rgba(0,0,0,0.35);border:1px solid #273044;">
{card_html}
            </td>
          </tr>

          <!-- FOOTER -->
          <tr>
            <td align="center" style="padding:32px 16px 8px;">
              <p style="margin:0;font-size:12px;line-height:1.5;color:#a4afc2;">
                {footer_text}
              </p>
            </td>
          </tr>

        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""


def _intake_cta_block(safe_intake_url: str) -> str:
    """So o link puro (sem botao) — pensado pro staff copiar e colar no
    WhatsApp, nunca clicar primeiro: o token e' de uso unico, entao abrir
    aqui antes consome o link e quebra o fluxo da aluna. Vazio se nao
    houver link (ex.: PUBLIC_WORKOUT_PUBLIC_BASE_URL ausente, mesma
    degradacao graciosa que o resto deste modulo ja usa pra nao derrubar
    um alerta interno por uma config que nao lhe diz respeito)."""
    if not safe_intake_url:
        return ''
    return f"""\
              <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin:0 0 28px;">
                <tr>
                  <td style="padding:0 0 10px;">
                    <p style="margin:0;font-size:11px;letter-spacing:0.16em;text-transform:uppercase;color:#a4afc2;font-weight:700;">
                      Próximo passo
                    </p>
                    <p style="margin:0;font-size:17px;font-weight:700;color:#f3f6fb;letter-spacing:-0.01em;">
                      Responder anamnese
                    </p>
                  </td>
                </tr>
                <tr>
                  <td style="padding:6px 0 0;">
                    <p style="margin:0 0 6px;font-size:13px;line-height:1.5;color:#a4afc2;">
                      Link pessoal dela, de uso único — envie por WhatsApp:
                    </p>
                    <p style="margin:0;font-size:12px;line-height:1.5;color:#a4afc2;word-break:break-all;font-family:'SF Mono','Menlo','Consolas',monospace;background:#0a0e1a;border:1px solid #273044;padding:10px 12px;border-radius:8px;">
                      {safe_intake_url}
                    </p>
                  </td>
                </tr>
              </table>"""
