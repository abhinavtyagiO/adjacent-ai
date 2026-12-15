"""Marketing API operations using the existing Unified Login grant."""

import hmac
import json
import re

import httpx

from app.errors import DomainError
from app.social.meta import Meta, safe_text, valid_id


def unavailable():
    return DomainError("META_AD_UNAVAILABLE", "Meta could not verify the advertising request.", 502)


class Marketing(Meta):
    def edge(self, path, grant, fields):
        rows = []
        after = None
        for _ in range(5):
            result = self.read(
                path, grant["token"], fields=fields, limit=50, **({"after": after} if after else {})
            )
            batch = result.get("data")
            if not isinstance(batch, list):
                raise unavailable()
            rows.extend(row for row in batch if isinstance(row, dict))
            paging = result.get("paging") or {}
            if not isinstance(paging, dict) or not paging.get("next"):
                return rows
            cursors = paging.get("cursors") or {}
            after = cursors.get("after") if isinstance(cursors, dict) else None
            if not isinstance(after, str):
                break
        raise unavailable()

    def assets(self, grant):
        scopes = set(self.scopes(grant) or [])
        result = {"can_manage": "ads_management" in scopes, "accounts": [], "pages": []}
        if scopes.intersection({"ads_management", "ads_read"}):
            for row in self.edge(
                "me/adaccounts",
                grant,
                "id,name,currency,timezone_name,account_status",
            ):
                if re.fullmatch(r"act_[0-9]{1,40}", safe_text(row.get("id"))):
                    result["accounts"].append(
                        {
                            "id": row["id"],
                            "name": safe_text(row.get("name")),
                            "currency": safe_text(row.get("currency"), 3),
                            "timezone": safe_text(row.get("timezone_name"), 80),
                            "status": row.get("account_status")
                            if type(row.get("account_status")) is int
                            else None,
                        }
                    )
        if "pages_show_list" in scopes:
            fields = "id,name,tasks,instagram_business_account{id,username}"
            try:
                pages = self.edge("me/accounts", grant, fields)
            except DomainError:
                if not valid_id(grant.get("subject")) or not valid_id(grant.get("business_id")):
                    raise
                pages = []
            if not pages and valid_id(grant.get("subject")) and valid_id(grant.get("business_id")):
                pages = self.edge(f"{grant['subject']}/assigned_pages", grant, fields)
            for row in pages:
                if not valid_id(row.get("id")):
                    continue
                identity = row.get("instagram_business_account") or {}
                result["pages"].append(
                    {
                        "id": row["id"],
                        "name": safe_text(row.get("name")),
                        "can_advertise": bool(
                            {"ADVERTISE", "MANAGE"}.intersection(row.get("tasks") or [])
                        ),
                        "instagram_id": identity["id"]
                        if isinstance(identity, dict) and valid_id(identity.get("id"))
                        else None,
                        "instagram_username": safe_text(identity.get("username"))
                        if isinstance(identity, dict)
                        else "",
                    }
                )
        return result

    def verify_assets(self, grant, ad):
        assets = self.assets(grant)
        accounts = [x for x in assets["accounts"] if x["id"] == ad.ad_account_id]
        pages = [x for x in assets["pages"] if x["id"] == ad.page_id and x["can_advertise"]]
        if not assets["can_manage"] or not accounts or accounts[0]["status"] != 1 or not pages:
            raise DomainError(
                "AD_ACCESS_REQUIRED", "Grant access to an active ad account and Page.", 403
            )
        if ad.currency != accounts[0]["currency"]:
            raise DomainError("AD_CURRENCY_CHANGED", "Use the advertising account currency.", 409)
        if ad.instagram_id and pages[0]["instagram_id"] != ad.instagram_id:
            raise DomainError(
                "AD_IDENTITY_CHANGED", "Choose the Instagram identity linked to the Page.", 409
            )

    def post(self, path, grant, fields, *, files=None):
        token = grant["token"]
        proof = hmac.new(self.secret.encode(), token.encode(), "sha256").hexdigest()
        encoded = {
            k: v if isinstance(v, str) else json.dumps(v, separators=(",", ":"))
            for k, v in fields.items()
        }
        try:
            response = self.client.post(
                f"https://graph.facebook.com/{self.s.meta_graph_version}/{path}",
                headers={"Authorization": f"Bearer {token}"},
                data={**encoded, "appsecret_proof": proof},
                files=files,
                follow_redirects=False,
            )
            data = response.json()
        except (ValueError, httpx.HTTPError):
            raise unavailable() from None
        if isinstance(data, dict) and response.is_success and not data.get("error"):
            return data
        error = data.get("error") if isinstance(data, dict) else None
        if isinstance(error, dict) and response.status_code in {400, 401, 403}:
            raise DomainError(
                "META_AD_REJECTED", "Meta rejected the configuration or permissions.", 422
            )
        raise unavailable()

    def create(self, edge, grant, fields, *, files=None):
        result = self.post(edge, grant, fields, files=files)
        if not valid_id(result.get("id")):
            raise unavailable()
        return result["id"]

    def video_status(self, grant, video):
        status = self.read(video, grant["token"], fields="status").get("status")
        if not isinstance(status, dict) or status.get("video_status") not in {
            "ready",
            "processing",
            "error",
        }:
            raise unavailable()
        return status["video_status"]
