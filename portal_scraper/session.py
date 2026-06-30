"""
Login and session management for the the claims portal / Fermion scraper.

HAR + JS analysis confirmed:
  - NO cookies. Session lives entirely in URL params: CFID, CFTOKEN (static),
    USID (static), RID (rotates per response).
  - RID for the NEXT request is embedded in every response as:
        request.mtoken="CFID=...&RID=<next_rid>"
  - Login uses client-side password hashing (SVClogin10024-mvs.js).
    Algorithm (from JSVCLoginSubmit):
        cslt        = SHA512(UPPER_USERNAME + "bing$748wOLly").upper()
        slePassword = SHA512(MD5(UPPER_PASSWORD) + cslt).upper()
        hpwd        = SHA512(MD5(original_password) + cslt).upper()
        Nonce       = globalnonce[:27] + SHA512(slePassword + globalnonce[28:]).upper()
    globalnonce is server-generated and injected into the login page as the
    first argument of JSVCDoLogin("...", ...).
"""

import hashlib
import re
import time

import requests

import config

REQUEST_DELAY_SECONDS = 1.0   # be polite on shared infra (HTML page requests)
BINARY_DELAY_SECONDS  = 0.2   # file downloads: the claims portal only handles the redirect to CloudFront


# ---------------------------------------------------------------------------
# Public interface
# ---------------------------------------------------------------------------

class PortalSession:
    """
    Manages auth state for the the claims portal URL-param-based session.

    Usage:
        s = PortalSession()
        s.login("your_uat_userid", "YourPlainTextPassword")
        resp = s.get(url_claim_list(stat=8, setpage=1, s.params))
    """

    def __init__(self) -> None:
        self._http = requests.Session()
        # No custom User-Agent: the UAT server uses AWS WAF which challenges
        # Chrome-like UAs that can't execute the WAF JS challenge.
        # The default Python-requests UA ("python-requests/x.y.z") passes through.
        self.cfid:    str | None = None
        self.cftoken: str | None = None
        self.usid:    str | None = None
        self._rid:    str | None = None

    # ------------------------------------------------------------------
    # Login
    # ------------------------------------------------------------------

    def login(self, userid: str, password: str) -> None:
        """
        Full automated login:
          1. GET the login page → extract globalnonce
          2. Compute hashed credentials (SHA512/MD5 per SVClogin JS)
          3. POST to act_login → follow redirect → extract session tokens
        """
        base = config.get_base_url()

        # Step 1: fetch login page and extract globalnonce
        login_page = self._http.get(base, timeout=15)
        login_page.raise_for_status()
        globalnonce = _extract_globalnonce(login_page.text)
        if not globalnonce:
            raise RuntimeError(
                "Could not find globalnonce on the login page. "
                "The site may have changed — check JSVCDoLogin in page source."
            )

        # Step 2: compute hashed credentials
        payload = _build_login_payload(userid, password, globalnonce)

        # Step 3: POST — server returns 302 → dsp_home with tokens in the URL
        # Prod base already has '?skip_browsertest=1', so join with '&'.
        sep = "&" if "?" in base else "?"
        login_url = f"{base}{sep}fusebox=MTRsec&fuseaction=act_login&"
        resp = self._http.post(login_url, data=payload, allow_redirects=True)
        resp.raise_for_status()

        self._update_tokens(resp.text, resp.url)

        if not self.usid:
            raise RuntimeError(
                "Login failed or session tokens not found after POST.\n"
                "Check your userid/password. If the site uses 2FA or CAPTCHA "
                "this scraper cannot handle it automatically."
            )

        print(f"[session] Logged in — USID={self.usid}  CFID={self.cfid}  RID={self._rid}")

    # ------------------------------------------------------------------
    # Session params dict
    # ------------------------------------------------------------------

    @property
    def params(self) -> dict:
        """All four session tokens as a dict, ready to merge into URL builders."""
        return {
            "CFID":    self.cfid,
            "CFTOKEN": self.cftoken,
            "USID":    self.usid,
            "RID":     self._rid,
        }

    # ------------------------------------------------------------------
    # HTTP
    # ------------------------------------------------------------------

    def get(self, url: str, timeout: float | None = None) -> requests.Response:
        """
        GET with polite delay; extracts the next RID from the response.

        timeout — read timeout in seconds.  None = wait forever (default).
        Raises requests.exceptions.Timeout on a hung request so callers can
        implement retry / window-splitting logic.
        """
        time.sleep(REQUEST_DELAY_SECONDS)
        resp = self._http.get(url, allow_redirects=True, timeout=timeout)
        resp.raise_for_status()
        self._update_tokens(resp.text, resp.url)
        return resp

    def get_binary(self, url: str, timeout: float | None = 30) -> requests.Response:
        """
        GET a binary file (image, HTM, etc.) with polite delay.

        Does NOT call _update_tokens — binary responses contain no mtoken JS,
        and the RID must not advance between file downloads on the same page
        (mirroring how the browser reuses request.mtoken for every 'Load' on
        the Documents page).

        Uses BINARY_DELAY_SECONDS (0.2s) instead of the full 1.0s page delay
        because the claims portal only handles the initial redirect; the actual file
        content is served by CloudFront.

        Returns the Response so the caller can read .content and the
        Content-Disposition header for the filename.
        """
        time.sleep(BINARY_DELAY_SECONDS)
        resp = self._http.get(url, allow_redirects=True, timeout=timeout)
        resp.raise_for_status()
        return resp

    def is_logged_in(self, html: str) -> bool:
        return "Logout" in html

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _update_tokens(self, html: str, url: str) -> None:
        """
        Parse the server-injected JS to get the next-request tokens:
            request.mtoken="CFID=124921&CFTOKEN=...&USID=XXXXXX&RID=7092845"
        """
        m = re.search(r'request\.mtoken\s*=\s*"([^"]+)"', html)
        if m:
            mtoken = m.group(1)
            self.cfid    = _qparam(mtoken, "CFID")    or self.cfid
            self.cftoken = _qparam(mtoken, "CFTOKEN") or self.cftoken
            self.usid    = _qparam(mtoken, "USID")    or self.usid
            self._rid    = _qparam(mtoken, "RID")     or self._rid
            return

        # Fallback: extract from the landing URL (useful right after login redirect)
        for param, attr in (("CFID", "cfid"), ("CFTOKEN", "cftoken"),
                             ("USID", "usid"), ("RID", "_rid")):
            val = _qparam(url, param)
            if val:
                setattr(self, attr, val)


# ---------------------------------------------------------------------------
# Login helpers
# ---------------------------------------------------------------------------

def _extract_globalnonce(html: str) -> str | None:
    """
    Find the globalnonce from:   JSVCDoLogin("MDYvMDM...", 5*60*1000, "fusebox=...")
    """
    m = re.search(r'JSVCDoLogin\s*\(\s*"([^"]+)"', html)
    return m.group(1) if m else None


def _build_login_payload(userid: str, password: str, globalnonce: str) -> dict:
    """
    Reimplement JSVCLoginSubmit hashing from SVClogin10024-mvs.js.

    Fields submitted:
        sleUserName  = plain userid
        slePassword  = SHA512(MD5(UPPER_PASSWORD) + cslt).upper()
        hpwd         = SHA512(MD5(original_password) + cslt).upper()
        Nonce        = globalnonce[:27] + SHA512(slePassword + globalnonce[28:]).upper()
        Login        = ""   (empty, required by form)
    """
    # Salt: SHA512(clean_upper_username + fixed_suffix).upper()
    clean_user = re.sub(r"\$.*", "", userid, flags=re.I).upper()
    cslt = _sha512(clean_user + "bing$748wOLly").upper()

    # slePassword uses uppercased, whitespace-stripped password.
    # JS calcMD5 returns UPPERCASE hex (hex_chr="0123456789ABCDEF"), so we must
    # uppercase the MD5 output before feeding it into SHA512.
    pwd_upper = password.strip().upper()
    sle_password = _sha512(_md5(pwd_upper).upper() + cslt).upper()

    # hpwd uses the original password as typed (not uppercased)
    hpwd = _sha512(_md5(password).upper() + cslt).upper()

    # Nonce: first 27 chars of server nonce + SHA512(slePassword + nonce[28:]).upper()
    nonce = globalnonce[:27] + _sha512(sle_password + globalnonce[28:]).upper()

    return {
        "sleUserName": userid,
        "slePassword": sle_password,
        "Nonce":       nonce,
        "hpwd":        hpwd,
        "Login":       "",
    }


# ---------------------------------------------------------------------------
# Crypto helpers (match JS calcMD5 / SHA512 behaviour exactly)
# ---------------------------------------------------------------------------

def _md5(s: str) -> str:
    """MD5 hex digest (lowercase), matching JS calcMD5."""
    return hashlib.md5(s.encode("utf-8")).hexdigest()


def _sha512(s: str) -> str:
    """SHA-512 hex digest (lowercase), matching JS CryptoJS.SHA512.toString(Hex)."""
    return hashlib.sha512(s.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# URL query-param extraction
# ---------------------------------------------------------------------------

def _qparam(text: str, name: str) -> str | None:
    m = re.search(rf"(?:^|[?&]){re.escape(name)}=([^&\"]+)", text)
    return m.group(1) if m else None
