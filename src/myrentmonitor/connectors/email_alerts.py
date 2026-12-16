"""IMAP email alert ingestion connector for Idealista and Fotocasa alerts."""

from __future__ import annotations

import email
import imaplib
import logging
import re
from email.header import decode_header
from email.message import Message
from urllib.parse import urlparse

from bs4 import BeautifulSoup, Tag

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors.base import (
    BaseConnector,
    extract_image_urls_from_html_element,
    extract_price,
    extract_rental_attributes,
    extract_rooms,
    extract_sqm,
    infer_zone_and_municipality,
    normalize_property_type,
)
from myrentmonitor.models import RawListing

logger = logging.getLogger(__name__)

_IDEALISTA_URL_RE = re.compile(
    r"https?://(?:www\.)?idealista\.com/(?:[a-z]{2}/)?inmueble/(\d+)",
    re.IGNORECASE,
)
_FOTOCASA_URL_RE = re.compile(
    r"https?://(?:www\.)?fotocasa\.es/[^\s\"'<>]*?(\d{6,})(?:/d|\b)",
    re.IGNORECASE,
)
_BADI_URL_RE = re.compile(
    r"https?://(?:www\.)?(?:badi\.com|badiapp\.com)/(?:[a-z]{2}/)?(?:rooms|habitaciones)/([a-zA-Z0-9_-]+)",
    re.IGNORECASE,
)


def _find_card_container(anchor: Tag) -> Tag:
    """Walk up from an anchor tag to find the nearest listing card container."""
    current: Tag | None = anchor
    for _ in range(5):
        parent = current.parent if current else None
        if not isinstance(parent, Tag):
            break
        text = parent.get_text(" ", strip=True)
        if extract_price(text) is not None and len(text) < 2000:
            return parent
        current = parent
    return anchor.parent if isinstance(anchor.parent, Tag) else anchor


def _clean_text(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def parse_idealista_email_html(html: str) -> list[RawListing]:
    """Parse Idealista alert email HTML into normalized `RawListing` objects."""
    if not html:
        return []

    soup = BeautifulSoup(html, "html.parser")
    listings: list[RawListing] = []
    seen_ids: set[str] = set()

    for anchor in soup.find_all("a", href=True):
        href = str(anchor["href"]).strip()
        match = _IDEALISTA_URL_RE.search(href)
        if not match:
            continue

        external_id = match.group(1)
        if external_id in seen_ids:
            continue

        container = _find_card_container(anchor)
        card_text = _clean_text(container.get_text(" ", strip=True))
        price = extract_price(card_text)
        if price is None:
            continue

        anchor_text = _clean_text(anchor.get_text(" ", strip=True))
        heading = container.find(["h1", "h2", "h3", "h4", "strong", "b"])
        heading_text = _clean_text(heading.get_text(" ", strip=True)) if heading else ""

        title = anchor_text if len(anchor_text) >= 10 else (heading_text or anchor_text)
        if not title or len(title) < 4:
            title = f"Alquiler Idealista #{external_id}"

        size_sqm = extract_sqm(card_text)
        rooms = extract_rooms(card_text)
        zone, municipality = infer_zone_and_municipality(
            f"{title} {card_text}", fallback_zone="Madrid"
        )
        prop_type = normalize_property_type(f"{title} {card_text}", rooms=rooms)
        image_urls = extract_image_urls_from_html_element(container, limit=8)
        attrs = extract_rental_attributes(title, card_text, prop_type)

        canonical_url = f"https://www.idealista.com/inmueble/{external_id}/"
        seen_ids.add(external_id)
        listings.append(
            RawListing(
                external_id=external_id,
                source="email_idealista",
                url=canonical_url,
                title=title[:500],
                description=card_text[:1500],
                property_type=prop_type,
                zone=zone,
                municipality=municipality,
                price=price,
                size_sqm=size_sqm,
                rooms=rooms,
                image_urls=image_urls,
                is_shared=bool(attrs["is_shared"]),
                max_roommates=attrs["max_roommates"],  # type: ignore[arg-type]
                has_private_bathroom=attrs["has_private_bathroom"],  # type: ignore[arg-type]
                has_terrace=attrs["has_terrace"],  # type: ignore[arg-type]
            )
        )

    return listings


def parse_fotocasa_email_html(html: str) -> list[RawListing]:
    """Parse Fotocasa alert email HTML into normalized `RawListing` objects."""
    if not html:
        return []

    soup = BeautifulSoup(html, "html.parser")
    listings: list[RawListing] = []
    seen_ids: set[str] = set()

    for anchor in soup.find_all("a", href=True):
        href = str(anchor["href"]).strip()
        match = _FOTOCASA_URL_RE.search(href)
        if not match:
            continue

        external_id = match.group(1)
        if external_id in seen_ids:
            continue

        container = _find_card_container(anchor)
        card_text = _clean_text(container.get_text(" ", strip=True))
        price = extract_price(card_text)
        if price is None:
            continue

        anchor_text = _clean_text(anchor.get_text(" ", strip=True))
        heading = container.find(["h1", "h2", "h3", "h4", "strong", "b"])
        heading_text = _clean_text(heading.get_text(" ", strip=True)) if heading else ""

        title = anchor_text if len(anchor_text) >= 10 else (heading_text or anchor_text)
        if not title or len(title) < 4:
            title = f"Alquiler Fotocasa #{external_id}"

        size_sqm = extract_sqm(card_text)
        rooms = extract_rooms(card_text)
        zone, municipality = infer_zone_and_municipality(
            f"{title} {card_text}", fallback_zone="Madrid"
        )
        prop_type = normalize_property_type(f"{title} {card_text}", rooms=rooms)
        image_urls = extract_image_urls_from_html_element(container, limit=8)
        attrs = extract_rental_attributes(title, card_text, prop_type)

        parsed_url = urlparse(href)
        clean_url = f"{parsed_url.scheme}://{parsed_url.netloc}{parsed_url.path}"
        seen_ids.add(external_id)
        listings.append(
            RawListing(
                external_id=external_id,
                source="email_fotocasa",
                url=clean_url,
                title=title[:500],
                description=card_text[:1500],
                property_type=prop_type,
                zone=zone,
                municipality=municipality,
                price=price,
                size_sqm=size_sqm,
                rooms=rooms,
                image_urls=image_urls,
                is_shared=bool(attrs["is_shared"]),
                max_roommates=attrs["max_roommates"],  # type: ignore[arg-type]
                has_private_bathroom=attrs["has_private_bathroom"],  # type: ignore[arg-type]
                has_terrace=attrs["has_terrace"],  # type: ignore[arg-type]
            )
        )

    return listings


def parse_badi_email_html(html: str) -> list[RawListing]:
    """Parse Badi alert email HTML into normalized `RawListing` objects."""
    if not html:
        return []

    soup = BeautifulSoup(html, "html.parser")
    listings: list[RawListing] = []
    seen_ids: set[str] = set()
    generic_cta_texts = {
        "ver habitacion",
        "ver habitación",
        "ver anuncio",
        "view room",
        "see room",
    }

    for anchor in soup.find_all("a", href=True):
        href = str(anchor["href"]).strip()
        match = _BADI_URL_RE.search(href)
        if not match:
            continue

        external_id = match.group(1)
        if external_id in seen_ids:
            continue

        container = _find_card_container(anchor)
        card_text = _clean_text(container.get_text(" ", strip=True))
        price = extract_price(card_text)
        if price is None:
            continue

        anchor_text = _clean_text(anchor.get_text(" ", strip=True))
        heading = container.find(["h1", "h2", "h3", "h4", "strong", "b"])
        heading_text = _clean_text(heading.get_text(" ", strip=True)) if heading else ""

        if anchor_text.lower() in generic_cta_texts and heading_text:
            title = heading_text
        elif len(anchor_text) >= 10:
            title = anchor_text
        else:
            title = heading_text or anchor_text
        if not title or len(title) < 4:
            title = f"Habitación Badi #{external_id}"

        description = card_text[:1500]
        size_sqm = extract_sqm(card_text)
        zone, municipality = infer_zone_and_municipality(
            f"{title} {card_text}", fallback_zone="Madrid"
        )
        image_urls = extract_image_urls_from_html_element(container, limit=8)
        attrs = extract_rental_attributes(title, description, "room")

        parsed_url = urlparse(match.group(0))
        clean_url = f"{parsed_url.scheme.lower()}://{parsed_url.netloc.lower()}{parsed_url.path}"
        seen_ids.add(external_id)
        listings.append(
            RawListing(
                external_id=external_id,
                source="email_alerts",
                url=clean_url,
                title=title[:500],
                description=description,
                property_type="room",
                zone=zone,
                municipality=municipality,
                price=price,
                size_sqm=size_sqm,
                image_urls=image_urls,
                is_shared=True,
                max_roommates=attrs["max_roommates"],  # type: ignore[arg-type]
                has_private_bathroom=attrs["has_private_bathroom"],  # type: ignore[arg-type]
                has_terrace=attrs["has_terrace"],  # type: ignore[arg-type]
            )
        )

    return listings


def _decode_mime_header(value: str | None) -> str:
    if not value:
        return ""
    parts: list[str] = []
    for chunk, charset in decode_header(value):
        if isinstance(chunk, bytes):
            parts.append(chunk.decode(charset or "utf-8", errors="replace"))
        else:
            parts.append(str(chunk))
    return "".join(parts)


def _extract_email_bodies(msg: Message) -> tuple[str, str]:
    html_parts: list[str] = []
    text_parts: list[str] = []
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_disposition() == "attachment":
                continue
            ctype = part.get_content_type()
            payload = part.get_payload(decode=True)
            if not payload:
                continue
            charset = part.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="replace")
            if ctype == "text/html":
                html_parts.append(decoded)
            elif ctype == "text/plain":
                text_parts.append(decoded)
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="replace")
            if msg.get_content_type() == "text/html":
                html_parts.append(decoded)
            else:
                text_parts.append(decoded)
    return "\n".join(html_parts), "\n".join(text_parts)


def parse_alert_email(
    sender: str,
    subject: str,
    html_body: str = "",
    text_body: str = "",
) -> list[RawListing]:
    """Dispatch an alert email to the appropriate portal parser."""
    meta = f"{sender} {subject}".lower()
    body = html_body or text_body
    if "idealista" in meta or "idealista.com/inmueble" in body.lower():
        return parse_idealista_email_html(body)
    if "fotocasa" in meta or "fotocasa.es" in body.lower():
        return parse_fotocasa_email_html(body)
    if "badi" in meta or "badi.com" in body.lower() or "badiapp.com" in body.lower():
        return parse_badi_email_html(body)
    return []


class EmailAlertsConnector(BaseConnector):
    """Reads unread Idealista and Fotocasa alert emails over IMAP."""

    name = "email_alerts"

    def __init__(self, max_messages: int = 50) -> None:
        self.max_messages = max_messages

    def is_configured(self, settings: Settings) -> bool:
        return bool(settings.imap_host and settings.imap_user and settings.imap_password)

    def fetch(
        self, searches: list[SearchProfile], settings: Settings
    ) -> list[RawListing]:
        if not self.is_configured(settings):
            logger.debug("EmailAlertsConnector not configured; skipping.")
            return []

        results: list[RawListing] = []
        seen_keys: set[tuple[str, str]] = set()
        imap: imaplib.IMAP4_SSL | None = None

        try:
            imap = imaplib.IMAP4_SSL(settings.imap_host or "")
            imap.login(settings.imap_user or "", settings.imap_password or "")
            status, _ = imap.select(settings.imap_folder)
            if status != "OK":
                logger.warning("Could not select IMAP folder '%s'.", settings.imap_folder)
                return []

            status, msg_nums = imap.search(None, "UNSEEN")
            if status != "OK" or not msg_nums or not msg_nums[0]:
                return []

            ids = msg_nums[0].split()[-self.max_messages :]
            for num in ids:
                fetch_status, data = imap.fetch(num, "(RFC822)")
                if fetch_status != "OK" or not data or not isinstance(data[0], tuple):
                    continue
                raw_bytes = data[0][1]
                msg = email.message_from_bytes(raw_bytes)
                sender = _decode_mime_header(msg.get("From"))
                subject = _decode_mime_header(msg.get("Subject"))
                html_body, text_body = _extract_email_bodies(msg)

                for listing in parse_alert_email(sender, subject, html_body, text_body):
                    key = (listing.source, listing.external_id)
                    if key not in seen_keys:
                        seen_keys.add(key)
                        results.append(listing)
        except (imaplib.IMAP4.error, OSError) as exc:
            logger.warning("IMAP email ingestion failed: %s", exc)
        except Exception as exc:  # pragma: no cover - defensive guard
            logger.warning("Unexpected error in EmailAlertsConnector: %s", exc)
        finally:
            if imap is not None:
                try:
                    imap.logout()
                except Exception:
                    pass

        logger.info("EmailAlertsConnector extracted %d listings.", len(results))
        return results
