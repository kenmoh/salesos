"""System email templates.

These are the emails StoreFlow itself sends — security mail that belongs to
the platform, not to a tenant. They live in code on purpose: the
``notification_templates`` table is tenant-scoped (and RLS-forced), so a
tenant admin could otherwise rewrite the body of a password-reset email and
point the link at their own page.

Brand assets are pulled from the web console origin (``{WEB_APP_URL}/logo.png``)
so the email and the app it links to always show the same icon.
"""

from html import escape

from app.core.config import settings


def brand_logo_url() -> str:
    """Absolute URL of the app icon shown at the top of system emails."""
    return f"{settings.web_app_url.rstrip('/')}/logo.png"


def render_password_reset_email(
    reset_url: str,
    reset_token: str,
    *,
    expires_in_hours: int = 2,
    brand_name: str = "StoreFlow",
    support_email: str | None = None,
) -> str:
    """Build the password-reset email body.

    The button opens the web console, so the reset can be finished on a
    phone or a desktop without the mobile app installed. The token is also
    printed as text for mail clients that mangle the link.
    """
    safe_url = escape(reset_url)
    safe_token = escape(reset_token)
    logo_url = escape(brand_logo_url())
    support_line = (
        f'<p style="margin:24px 0 0;font-size:13px;line-height:1.6;color:#6b7280">'
        f"Need help? Reply to this email or contact {escape(support_email)}.</p>"
        if support_email
        else ""
    )
    return f"""\
<div style="margin:0;padding:32px 16px;background:#f6f7f9;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#111827">
  <div style="max-width:520px;margin:0 auto;background:#ffffff;border:1px solid #e5e7eb;border-radius:12px;padding:32px">
    <img src="{logo_url}" width="48" height="48" alt="{escape(brand_name)}" style="display:block;width:48px;height:48px;border-radius:12px;margin:0 0 20px">
    <h1 style="margin:0 0 12px;font-size:22px;line-height:1.3">Reset your {escape(brand_name)} password</h1>
    <p style="margin:0 0 20px;font-size:15px;line-height:1.6;color:#4b5563">
      We received a request to reset the password for your {escape(brand_name)} account.
      Choose a new password using the button below. This link expires in {expires_in_hours} hours.
    </p>
    <p style="margin:0 0 24px">
      <a href="{safe_url}" style="display:inline-block;background:#5e33cb;color:#ffffff;text-decoration:none;font-weight:600;font-size:15px;padding:12px 22px;border-radius:8px">
        Set a new password
      </a>
    </p>
    <p style="margin:0 0 8px;font-size:13px;line-height:1.6;color:#6b7280">
      If the button does not work, paste this token into the reset form:
    </p>
    <p style="margin:0 0 24px;padding:12px;background:#f3f4f6;border-radius:8px;font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:13px;line-height:1.5;word-break:break-all;color:#111827">
      {safe_token}
    </p>
    <p style="margin:0;font-size:13px;line-height:1.6;color:#6b7280">
      If you did not request this, you can safely ignore this email — your
      password will not change.
    </p>
    {support_line}
  </div>
</div>"""
