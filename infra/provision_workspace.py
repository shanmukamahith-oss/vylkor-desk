"""Provision only app-owned demo artifacts; publish reader access on safe files individually."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import sys
from urllib.parse import quote
import httpx

from workspace_auth import ROOT, Vault

DRIVE = "https://www.googleapis.com/drive/v3"
CAL = "https://www.googleapis.com/calendar/v3"
SHEETS = "https://sheets.googleapis.com/v4/spreadsheets"
DOCS = "https://docs.googleapis.com/v1/documents"
SLIDES = "https://slides.googleapis.com/v1/presentations"
MIME = "application/vnd.google-apps."
MARK = "vylkor-desk-live-v1"
TABS = {"Service":["Reference","Appliance","Visit (IST)","Status"],
        "Escalations":["Reference","Queue","Status","Created (UTC)"]}


class Setup:
    def __init__(self, vault: Vault, http: httpx.Client):
        self.vault,self.http=vault,http
        refreshed=http.post("https://oauth2.googleapis.com/token",data={
            "client_id":vault.read("workspace-client-id"),"client_secret":vault.read("workspace-client-secret"),
            "refresh_token":vault.read("workspace-refresh-token"),"grant_type":"refresh_token"})
        if refreshed.status_code!=200:
            raise RuntimeError("Workspace offline grant refresh failed (HTTP %d)."%refreshed.status_code)
        self.headers={"Authorization":"Bearer "+refreshed.json()["access_token"]}
        owner=self.api("GET","https://openidconnect.googleapis.com/v1/userinfo")
        if owner.get("email")!=vault.account or not owner.get("email_verified"):
            raise RuntimeError("Workspace grant does not match the confirmed Google Cloud owner.")
        self.cloud={"Authorization":"Bearer "+vault.run(["auth","print-access-token"]).decode().strip()}
        self.config_url=f"https://firestore.googleapis.com/v1/projects/{vault.project}/databases/(default)/documents/vylkor_setup/workspace"
        found=http.get(self.config_url,headers=self.cloud)
        if found.status_code not in (200,404):
            raise RuntimeError(f"Cannot read provisioning checkpoint (HTTP {found.status_code}).")
        self.config={k:v["stringValue"] for k,v in found.json().get("fields",{}).items()}

    def checkpoint(self,key:str,value:str)->None:
        response=self.http.patch(self.config_url,params={"updateMask.fieldPaths":key},headers=self.cloud,
            json={"fields":{key:{"stringValue":value}}})
        response.raise_for_status()
        self.config[key]=value

    def api(self,method:str,url:str,*,data:dict|None=None,params:dict|None=None)->dict:
        r=self.http.request(method,url,json=data,params=params,headers=self.headers)
        if r.status_code>=300:
            detail=r.json().get("error",{}) if "json" in r.headers.get("content-type","") else {}
            msg=detail.get("message","") if isinstance(detail,dict) else ""
            raise RuntimeError(f"{method} {url.split('?')[0]}: HTTP {r.status_code} {msg[:250]}")
        return r.json() if r.content else {}

    def drive_file(self,key:str,name:str,mime:str,parent:str|None=None,metadata:dict|None=None)->str:
        query=f"trashed=false and appProperties has {{ key='vylkorSetup' and value='{key}' }}"
        hits=self.api("GET",DRIVE+"/files",params={"q":query,"fields":"files(id,name,mimeType,parents),nextPageToken"})["files"]
        if len(hits)>1: raise RuntimeError("Duplicate app artifacts require reconciliation: "+key)
        if hits:
            doc=hits[0]
            if doc["mimeType"]!=MIME+mime or (parent and parent not in doc.get("parents",[])):
                raise RuntimeError("App artifact type or parent changed: "+key)
        else:
            body={"name":name,"mimeType":MIME+mime,"appProperties":{"vylkorSetup":key,**(metadata or {})}}
            if parent: body["parents"]=[parent]
            doc=self.api("POST",DRIVE+"/files",data=body,params={"fields":"id,name,mimeType"})
        return str(doc["id"])

    def share_safe(self,file_id:str)->None:
        target=DRIVE+"/files/"+file_id+"/permissions"
        perms=self.api("GET",target,params={"fields":"permissions(id,type,role,allowFileDiscovery)"})["permissions"]
        anyone=[p for p in perms if p["type"]=="anyone"]
        if any(p["role"]!="reader" or p.get("allowFileDiscovery") for p in anyone):
            raise RuntimeError("Unexpected public permission; inspect this artifact before continuing.")
        if not anyone:
            self.api("POST",target,data={"type":"anyone","role":"reader","allowFileDiscovery":False})
        check=self.api("GET",target,params={"fields":"permissions(type,role,allowFileDiscovery)"})
        assert any(p["type"]=="anyone" and p["role"]=="reader" and not p.get("allowFileDiscovery") for p in check["permissions"])

    def proof_directory(self, parent: str, targets: dict[str, str]) -> str:
        folder = self.drive_file("proof-shortcuts-v1", "Vylkor Desk · Public demo proofs", "folder", parent)
        def contents() -> list[dict]:
            listing = self.api("GET", DRIVE + "/files", params={
                "q": f"'{folder}' in parents and trashed=false", "pageSize": 100,
                "fields": "nextPageToken,files(id,mimeType,shortcutDetails(targetId))"})
            if listing.get("nextPageToken"):
                raise RuntimeError("Unexpected size of public proof directory.")
            for item in listing["files"]:
                if item["mimeType"] != MIME+"shortcut" or item.get("shortcutDetails",{}).get("targetId") not in targets.values():
                    raise RuntimeError("Unexpected file in the proof directory. Inspect before sharing.")
            return listing["files"]
        existing = {item["shortcutDetails"]["targetId"] for item in contents()}
        for label,target in targets.items():
            if target not in existing:
                self.api("POST",DRIVE+"/files",data={"name":label,"parents":[folder],
                    "mimeType":MIME+"shortcut","shortcutDetails":{"targetId":target}})
        if {i["shortcutDetails"]["targetId"] for i in contents()} != set(targets.values()):
            raise RuntimeError("Proof directory failed readback.")
        self.share_safe(folder)
        return folder

    def dispatch_calendar(self)->str:
        key="GOOGLE_CALENDAR_ID"
        if not self.config.get(key):
            if self.config.get("calendarState")=="creating":
                raise RuntimeError("A previous calendar submission may have succeeded. Reconcile its ID before another creation.")
            self.checkpoint("calendarState","creating")
            result=self.api("POST",CAL+"/calendars",data={"summary":"Vylkor Desk Dispatch",
              "description":"Dedicated synthetic hackathon dispatch calendar. Vylkor Desk Live Prototype.","timeZone":"Asia/Kolkata"})
            self.checkpoint(key,result["id"])
        target=self.config[key]
        actual=self.api("GET",CAL+"/calendars/"+quote(target,safe=""))
        assert actual["id"]==target and actual["summary"]=="Vylkor Desk Dispatch"
        self.checkpoint("calendarState","ready")
        return target

    def ledger(self,folder:str)->str:
        file_id=self.drive_file("ledger-v1","Vylkor Desk Live Service & Escalation Ledger","spreadsheet",folder)
        base=SHEETS+"/"+file_id
        sheet=self.api("GET",base,params={"fields":"spreadsheetId,sheets(properties(sheetId,title))"})
        ids={s["properties"]["title"]:s["properties"]["sheetId"] for s in sheet.get("sheets",[])}
        requests=[]
        if "Sheet1" in ids and "Service" not in ids:
            requests.append({"updateSheetProperties":{"properties":{"sheetId":ids["Sheet1"],"title":"Service"},"fields":"title"}})
            ids["Service"]=ids["Sheet1"]
        for name in TABS:
            if name not in ids:
                requests.append({"addSheet":{"properties":{"title":name}}})
        if requests:self.api("POST",base+":batchUpdate",data={"requests":requests})
        for name,headers in TABS.items():
            cell=base+"/values/"+quote(name+"!A1:D1",safe="")
            current=self.api("GET",cell).get("values",[])
            if current and current!=[headers]:raise RuntimeError("Existing ledger header differs for "+name)
            if not current:self.api("PUT",cell,params={"valueInputOption":"RAW"},data={"values":[headers]})
        self.share_safe(file_id)
        return file_id

    def run(self)->dict:
        folder=self.drive_file(MARK,"Vylkor Desk Live Prototype","folder")
        perms=self.api("GET",DRIVE+"/files/"+folder+"/permissions",params={"fields":"permissions(type,role)"})
        if any(p["type"] in {"anyone","domain"} for p in perms["permissions"]):raise RuntimeError("Demo folder must be private.")
        calendar=self.dispatch_calendar()
        ledger=self.ledger(folder)
        deck=self.drive_file("weekly-v1","Vylkor Desk Weekly Ops Deck","presentation",folder)
        assert self.api("GET",SLIDES+"/"+deck)["presentationId"]==deck
        self.share_safe(deck)
        catalog=json.loads((ROOT/"mcp-servers/vylkor_mcp/catalog/demo.json").read_text())
        policy_docs={}
        for entry in catalog:
            title=entry["title"]; tag=entry["id"]
            doc=self.drive_file("policy-"+tag,title,"document",folder,{"appliance":entry["appliance"],"kind":entry["kind"]})
            content=title+"\n\n"+entry["text"]+"\n\nVylkor Desk · Dedicated hackathon service policy."
            current=self.api("GET",DOCS+"/"+doc)
            existing="".join(elem.get("textRun",{}).get("content","") for para in current.get("body",{}).get("content",[]) for elem in para.get("paragraph",{}).get("elements",[]))
            if not existing.strip():
                self.api("POST",DOCS+"/"+doc+":batchUpdate",data={"requests":[{"insertText":{"location":{"index":1},"text":content}}]})
            elif content.strip() != existing.strip():raise RuntimeError("App policy was edited; review before publishing: "+tag)
            self.share_safe(doc)
            policy_docs[tag]=doc
        public_doc=next(iter(policy_docs.values()))
        directory=self.proof_directory(folder,{"Live service and escalation ledger":ledger,"Weekly operations":deck,
                                              **{key.replace("-"," "):doc for key,doc in policy_docs.items()}})
        values={"GOOGLE_PROOF_FOLDER_ID":directory,"GOOGLE_DRIVE_SOP_FOLDER_ID":folder,"GOOGLE_SERVICE_DOC_FOLDER_ID":folder,
          "GOOGLE_CALENDAR_ID":calendar,"GOOGLE_SHEET_ID":ledger,"GOOGLE_SLIDES_ID":deck,
          "GOOGLE_PROOF_DOC_ID":public_doc,"GOOGLE_ESCALATION_SHEET_NAME":"Escalations","GOOGLE_SHEET_RANGE":"Service!A:D"}
        for key,value in values.items():
            if self.config.get(key)!=value:self.checkpoint(key,value)
        folder_url=f"https://drive.google.com/drive/folders/{folder}"
        return {"env":values,"proofLinks":{"folder":"https://drive.google.com/drive/folders/"+directory,"sheet":"https://docs.google.com/spreadsheets/d/"+ledger+"/edit",
          "slides":"https://docs.google.com/presentation/d/"+deck+"/edit","doc":"https://docs.google.com/document/d/"+public_doc+"/edit"},
          "ownerFolder":folder_url,"docs":policy_docs}


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--project",required=True);p.add_argument("--account",required=True)
    args=p.parse_args()
    with httpx.Client(timeout=30) as http:
        result=Setup(Vault(args.project,args.account),http).run()
    manifest=ROOT/".local/workspace-resources.json";manifest.parent.mkdir(exist_ok=True)
    manifest.write_text(json.dumps(result,indent=2)+"\n")
    print(json.dumps(result["proofLinks"],indent=2))
