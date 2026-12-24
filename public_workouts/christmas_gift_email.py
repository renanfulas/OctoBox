"""Conteudo do e-mail da campanha de Natal (mesma linha visual do pop-up)."""

from __future__ import annotations

from html import escape

from .notifications import _curva_email_shell

SUBJECT = '🎁 Seu presente de Natal chegou'
_PREHEADER = 'Dê o primeiro mês da Curva de presente para quem você quiser.'
_IMAGE_PATH = '/static/images/curva/natal-presente.gif'


def build_gift_email(*, share_url: str, base_url: str) -> tuple[str, str]:
    """(texto, html) do e-mail de um aluno; `share_url` abre o WhatsApp."""
    text = (
        'O Renan te deseja um excelente Natal!\n\n'
        'De presente, você ganhou uma indicação: o primeiro mês grátis para uma pessoa '
        'que você escolher.\n\n'
        'Pra quem você quer dar esse presente de Natal?\n'
        f'Compartilhar no WhatsApp: {share_url}\n\n'
        'Vale para uma pessoa nova no plano Essencial, até 05/01. Depois do primeiro mês, '
        'R$ 97 por mês, com cancelamento quando quiser.\n\n'
        'Para não receber mais novidades da Curva, responda SAIR CURVA.\n'
    )
    image_url = escape(base_url.rstrip('/') + _IMAGE_PATH)
    card_html = f"""\
              <img src="{image_url}" width="440" alt="Presente de Natal com gorro do Papai Noel" style="display:block;width:100%;max-width:440px;height:auto;margin:0 auto 24px;border:0;border-radius:16px;">
              <p style="margin:0 0 14px;text-align:center;font-size:11px;letter-spacing:0.24em;text-transform:uppercase;color:#ffd36e;font-weight:800;">
                ✦ Presente de Natal ✦
              </p>
              <h1 class="h1" style="margin:0 0 18px;text-align:center;font-size:30px;line-height:1.12;letter-spacing:-0.035em;font-weight:800;color:#f3f6fb;">
                Pra quem você quer dar esse presente?
              </h1>
              <p style="margin:0 0 28px;text-align:center;font-size:16px;line-height:1.65;color:#c4d0e4;">
                O Renan te deseja um excelente Natal! De presente, você ganhou uma indicação:
                <strong style="color:#f3f6fb;">o primeiro mês grátis</strong> para uma pessoa que você escolher.
              </p>
              <table role="presentation" align="center" cellpadding="0" cellspacing="0" border="0" style="margin:0 auto 22px;">
                <tr>
                  <td bgcolor="#25d366" style="border-radius:14px;">
                    <a href="{escape(share_url)}" style="display:inline-block;padding:17px 30px;font-size:16px;font-weight:800;color:#06240f;text-decoration:none;border-radius:14px;">
                      Compartilhar no WhatsApp
                    </a>
                  </td>
                </tr>
              </table>
              <p style="margin:0;text-align:center;font-size:12px;line-height:1.6;color:#8d9ab2;">
                Vale para uma pessoa nova no plano Essencial, até 05/01.<br>
                Depois do primeiro mês, R$ 97 por mês, com cancelamento quando quiser.
              </p>"""
    html = _curva_email_shell(
        title='Presente de Natal — Curva',
        preheader=_PREHEADER,
        card_html=card_html,
        footer_text=(
            '— Curva Treino &amp; Nutrição<br>'
            'Para não receber mais novidades, responda este e-mail com SAIR CURVA.'
        ),
    )
    return text, html
