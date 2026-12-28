"""Use an isolated Home Assistant test installation against a temporary HTTPS service."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
from datetime import timedelta
import zipfile
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


async def core():
    settings, replacement = json.loads(sys.stdin.readline())
    print('Loading Home Assistant test environment', flush=True)
    from homeassistant import bootstrap, core, loader
    from homeassistant.config_entries import SOURCE_USER, SOURCE_RECONFIGURE
    from homeassistant.const import __version__
    from homeassistant.config_entries import ConfigEntryState
    from homeassistant.helpers import entity_registry as er
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
        with zipfile.ZipFile(sys.argv[2]) as package:
            package.extractall(temp)
        hass = core.HomeAssistant(temp)
        loader.async_setup(hass)
        hass.config.skip_pip = True
        try:
            await bootstrap.async_from_config_dict({
                "homeassistant":{"name":"Bridge lab","time_zone":"Asia/Shanghai","latitude":0,
                                 "longitude":0,"elevation":0,"country":"CN","unit_system":"metric"},
                "http":{"server_host":"127.0.0.1","server_port":19277},
            },hass)
            await hass.async_start()
            await hass.async_block_till_done()
            api = hass.config_entries.flow
            print("Test core ready", flush=True)
            flow = await api.async_init("guotrace_bridge", context={"source":SOURCE_USER})
            assert flow["type"] == "form", flow["type"]
            pin = settings["token"].split(".")[1]
            invalid = settings["token"].replace(pin,"0"*64)
            err = await api.async_configure(flow["flow_id"], user_input=dict(settings,token=invalid))
            assert err["errors"]["base"] == "invalid_auth", err["type"]
            result = await api.async_configure(flow["flow_id"], user_input=settings)
            assert result["type"] == "create_entry",result.get("errors")
            await hass.async_block_till_done()
            entry = result["result"]
            assert entry.state == ConfigEntryState.LOADED, entry.state
            entities = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
            assert len(entities)==17, len(entities)
            key = next(e.entity_id for e in entities if e.unique_id.endswith("_all_ready_for_pickup"))
            status = hass.states.get(key)
            assert status.state == "1", status.state
            assert status.attributes["has_full_tracking"] and status.attributes["completed_days"]==30
            assert status.attributes["parcels"][0]["tracking_number"]=="DEMO12345"
            assert status.attributes["parcels"][0]["pickup_code"]=="DEMO-123"
            assert status.attributes["parcels"][0]["pickup_source"]=="manual"
            assert status.attributes["parcels"][0]["pickup_station"]=="模拟驿站"
            parcel = status.attributes["parcels"][0]
            assert parcel["route_cities"] == ["上海", "苏州", "杭州"]
            assert "PRIVATE" not in str(parcel) and "timeline" not in parcel
            print("HA",__version__,"TLS verification + config + sensors + pickup OK",flush=True)
            await check_update(hass, entry, key, entities)
            await check_automations(hass, entry, key, entities, temp)
            flow = await api.async_init("guotrace_bridge", context={"source":SOURCE_RECONFIGURE,"entry_id":entry.entry_id})
            result = await api.async_configure(flow["flow_id"],user_input=settings)
            assert result["type"]=="abort" and result["reason"]=="reconfigure_successful"
            await hass.async_block_till_done()
            assert hass.states.get(key).state=="1"
            # A valid token for another HAOS app must never replace the existing entry.
            flow = await api.async_init("guotrace_bridge", context={"source":SOURCE_RECONFIGURE,"entry_id":entry.entry_id})
            mismatch = await api.async_configure(flow["flow_id"], user_input=replacement)
            assert mismatch["type"] == "abort" and mismatch["reason"] == "unique_id_mismatch"
            assert dict(entry.data) == settings and hass.states.get(key).state == "1"
            assert await hass.config_entries.async_unload(entry.entry_id)
            await hass.async_block_till_done()
            flow = await api.async_init("guotrace_bridge", context={"source":SOURCE_USER})
            added = await api.async_configure(flow["flow_id"], user_input=replacement)
            assert added["type"] == "create_entry"
            await hass.async_block_till_done()
            new_entry = added["result"]
            assert new_entry.state == ConfigEntryState.LOADED and new_entry.unique_id != entry.unique_id
            new_entities = er.async_entries_for_config_entry(er.async_get(hass), new_entry.entry_id)
            new_key = next(e.entity_id for e in new_entities if e.unique_id.endswith("_all_ready_for_pickup"))
            waiting = hass.states.get(new_key)
            assert new_key != key and waiting.state == "1"
            active, = waiting.attributes["parcels"]
            assert active["pickup_code"] == "03-002" and "D-07" not in str(waiting.attributes)
            assert "03－002" not in str(active)
            print("Masked contact + complete pickup number -> HTTPS -> HA pickup sensor OK", flush=True)
            done_key = next(e.entity_id for e in new_entities if e.unique_id.endswith("_all_done"))
            delivered = hass.states.get(done_key)
            assert delivered.state == "1" and delivered.attributes["parcels"][0]["canonical_status"] == "delivered"
            assert "D-07" not in str(delivered.attributes)
            print("Manual refresh -> HTTPS snapshot -> HA completed sensor, no old code OK",flush=True)
            assert await hass.config_entries.async_unload(new_entry.entry_id)
            print("Migration: different instance refused on reconfigure, separate entry and sensors OK",flush=True)
            from homeassistant.components.frontend import DATA_PANELS
            assert "guotrace-docker" not in hass.data[DATA_PANELS]
            from homeassistant.components import frontend
            frontend.async_register_built_in_panel(hass, "lovelace", sidebar_title="裹迹 Docker",
                                                   frontend_url_path="guotrace-packages")
            assert await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()
            assert "guotrace-docker" not in hass.data[DATA_PANELS]
            assert await hass.config_entries.async_unload(entry.entry_id)
            assert "guotrace-packages" in hass.data[DATA_PANELS]
            print("Reconfigure, unload and preserving existing sidebar OK",flush=True)
        finally:
            await hass.async_stop(force=True)


async def check_update(hass, entry, pickup, entities):
    from homeassistant.helpers import device_registry as dr
    from homeassistant.loader import async_get_integration
    update = next(e for e in entities if e.entity_id.startswith("update."))
    device = dr.async_get(hass).async_get(update.device_id)
    assert device.configuration_url == entry.data["url"] + "/#bridge"
    co = entry.runtime_data
    base = co.data
    current = str((await async_get_integration(hass, "guotrace_bridge")).version)
    initial = hass.states.get(update.entity_id)
    assert initial.state == 'off', initial
    assert initial.attributes["installed_version"] == current
    assert initial.attributes["bundled_version"] == current
    assert not initial.attributes["supported_features"] & 1
    assert not initial.attributes["daily_check"]
    for data, expected in [
        (None, "unknown"),
        ({"current":"older"}, "unknown"),
        ({"current":"0.1.0"}, "off"),
        ({"current":"0.3.3","latest":"0.3.3","checked":1}, "off"),
        ({"current":"0.4.1","failed":True}, "unknown"),
        ({"current":"0.4.2"}, "off"),
        ({"current":current,"latest":"0.1.0","checked":10}, "off"),
        ({"current":current,"latest":"https://invalid.test","auto":True,"checked":1}, "unknown"),
        ({"current":current,"failed":True}, "unknown"),
        ({"current":current,"latest":"99.10.1","checked":1,"auto":True}, "on"),
        ({"current":"99.1.0","failed":True}, "on"),
    ]:
        co.async_set_updated_data(dict(base,versions=data))
        await hass.async_block_till_done()
        updated = hass.states.get(update.entity_id)
        assert updated.state == expected, updated
        if data and data.get("current") in ("0.3.3", "0.4.1"):
            assert "应用仓库" in updated.attributes["release_summary"], updated.attributes["release_summary"]
            assert data["current"] in updated.attributes["release_summary"]
            assert updated.attributes["release_url"].endswith("/UPDATING.md")
        else:
            assert updated.attributes["release_url"].endswith("/CHANGELOG.md")
        if expected=="on":
            assert updated.attributes["latest_version"] in ("99.1.0","99.10.1")
        assert "DEMO-123" not in str(updated) and entry.data["token"] not in str(updated)
        assert hass.states.get(pickup).state == "1"
    co.async_set_updated_data(base)
    await hass.async_block_till_done()
    print("HA update entity, local package, remote versions, legacy server and check failures OK (HAOS migration links verified)",flush=True)


async def check_automations(hass, entry, pickup, entities, temp):
    import copy
    from homeassistant import setup
    from homeassistant.core import callback
    from homeassistant.components import frontend
    from custom_components.guotrace_bridge import install_blueprints
    from custom_components.guotrace_bridge.changes import EVENT
    installed = Path(temp) / "blueprints/automation/guotrace_bridge"
    assert len(list(installed.glob("*.yaml"))) == 2
    assert hass.data[frontend.DATA_PANELS]["guotrace-docker"].sidebar_title == "裹迹 Docker"
    scope = next(e.entity_id for e in entities if e.unique_id.endswith("_all_all"))
    record = []
    @callback
    def receive(call):
        record.append(call.data["message"])
    hass.services.async_register("test_sink", "notify", receive)
    hass.services.async_register("notify", "mobile_app_lab", receive)
    spoken = []
    @callback
    def speaker(call):
        spoken.append(dict(call.data))
    hass.services.async_register("xiaomi_miot", "intelligent_speaker", speaker)
    events = []
    @callback
    def collect(event):
        events.append(event.data)
    hass.bus.async_listen(EVENT,collect)
    def rule(name, filename, **args):
        return {"id":name,"alias":name, "use_blueprint":{
            "path":"guotrace_bridge/"+filename+".yaml","input":args}}
    def output(label):
        return [{"action":"test_sink.notify","data":{"message":label}}]
    from homeassistant.util import dt as dt_util
    current = dt_util.now()
    config = {"automation":[
        rule("pickup","pickup_reminder",pickup_sensor=pickup,reminder_action=output("count")),
        rule("watch","parcel_updates",scope_sensor=scope,watch_scope="followed",
             watch_mode="progress",channels=["mobile","other"],mobile_actions="notify.mobile_app_lab",
             reminder_action=output("follow")),
        rule("pickup_event","parcel_updates",scope_sensor=scope,reminder_action=output("pickup")),
        rule("speaker","parcel_updates",scope_sensor=scope,channels=["xiaomi"],
             speakers=["media_player.example_play_control"],reminder_action=output("unexpected")),
        rule("wrong_id","parcel_updates",scope_sensor=scope,watch_ids="gt_missing",
             reminder_action=output("wrong")),
        rule("quiet","parcel_updates",scope_sensor=scope,quiet_enabled=True,
             quiet_start=(current-timedelta(hours=1)).strftime("%H:%M:%S"),
             quiet_end=(current+timedelta(hours=1)).strftime("%H:%M:%S"),reminder_action=output("loud")),
    ]}
    await hass.async_add_executor_job((Path(temp)/"configuration.yaml").write_text, json.dumps(config))
    if "automation" in hass.config.components:
        await hass.services.async_call("automation","reload",{},blocking=True)
    else:
        assert await setup.async_setup_component(hass,"automation",config)
    await hass.async_block_till_done()
    autos = hass.states.async_all("automation")
    assert len(autos)==len(config["automation"]) and all(a.state=="on" for a in autos), [(a.entity_id,a.state) for a in autos]
    assert not record and not events and not spoken
    co = entry.runtime_data
    snapshot = copy.deepcopy(co.data)
    row = dict(snapshot["items"][0],watch_id="gt_demo",parcel_id="second",followed=True)
    snapshot["items"].append(row)
    co.async_set_updated_data(copy.deepcopy(snapshot))
    await hass.async_block_till_done()
    assert set(record) == {"count","pickup","follow","1件快递到驿站了，请记得取件。"}, record
    assert len(events)==1 and "DEMO-123" not in str(events) and "模拟驿站" not in str(events) and "DEMO12345" not in str(events)
    assert spoken == [{"entity_id":"media_player.example_play_control",
                       "text":"1件快递到驿站了，请记得取件。","execute":False}], spoken
    spoken.clear()
    record.clear()
    row["scan_ref"] = "next"
    row["pickup_station"] = ""
    co.async_set_updated_data(copy.deepcopy(snapshot))
    await hass.async_block_till_done()
    assert set(record)=={"follow","1件快递可以取件了。"}, record
    record.clear()
    co.async_set_updated_data(copy.deepcopy(snapshot))
    await hass.async_block_till_done()
    assert not record and len(events)==2
    from homeassistant.helpers.update_coordinator import UpdateFailed
    co.async_set_update_error(UpdateFailed("fixture offline"))
    await hass.async_block_till_done()
    row["scan_ref"] = "restored"
    co.async_set_updated_data(copy.deepcopy(snapshot))
    await hass.async_block_till_done()
    assert not record and len(events)==2
    assert not spoken
    print("Xiaomi speaker target, voice-only mode and no repeated announcement OK",flush=True)
    personal = installed / "pickup_reminder.yaml"
    await hass.async_add_executor_job(personal.write_text,"# edited locally","utf8")
    await hass.async_add_executor_job(install_blueprints,installed)
    assert await hass.async_add_executor_job(personal.read_text,"utf8")=="# edited locally"
    print("Sidebar, both blueprint automations, quiet hours, followed/ID scope, mobile sink, repeat and recovery OK",flush=True)


async def fixture():
    sys.path.insert(0,str(ROOT))
    from aiohttp import web
    from engine.api import CainiaoClient
    from engine.models import TrackingEvent
    from server import Manager, build
    from vault import tls
    from domain_fixture import certificate
    with tempfile.TemporaryDirectory() as temp, tempfile.TemporaryDirectory() as other:
        m=Manager(temp)
        m.store.put("demo",dict(id="demo", name="本地样例", site="jd", last=1234,
            enabled=False, state="ok", rows=[dict(parcel_id="test",title="样例",
            canonical_status="in_transit",tracking_number="DEMO12345",
            route_cities=["上海","杭州"],timeline=[{"text":"到达杭州市"},{"text":"到达苏州市"},
                {"text":"到达上海市，联系PRIVATE"}])]))
        await m.request('ticket',{'id':'demo','parcel':'test','code':'DEMO-123','station':'模拟驿站'},'fixture')
        context = tls(Path(temp),"127.0.0.1")
        token = m.bridge.issue(True,full_tracking=True,completed_days=30)["key"]
        certs = Path(temp)/"web"
        certs.mkdir()
        certificate(certs,"parcel.example.test")
        with patch.dict(os.environ, WEB_ORIGIN="https://parcel.example.test",WEB_TLS_DIR=str(certs)):
            runner=web.AppRunner(build(m,hashlib.sha256(os.urandom(32)).hexdigest(),"127.0.0.1",18445,
                                       ssl_context=context))
        await runner.setup()
        await web.TCPSite(runner,"127.0.0.1",0,ssl_context=context).start()
        second=None
        try:
            payload={"url":"https://127.0.0.1:"+str(runner.addresses[0][1]),"token":token}
            fresh=Manager(other)
            item = CainiaoClient(None, "unb=demo; cookie2=test")._parse_package(dict(
                mailNo="TEST0012346", statusDesc="待取件", latestTime="2026-12-25 11:30",
                lastLogisticDetail="已到达驿站，取件号【03－002】，联系电话 138****0000"), "样例")
            assert item is not None
            waiting = dict(item.as_dict(), entry_id="demo")
            fresh.store.put("demo",dict(id="demo",name="新实例",site="cainiao",last=1234,
                enabled=False, state="ok", creds={"cookie":"unb=demo; cookie2=test"},
                rows=[waiting, dict(parcel_id="p",entry_id="demo",tracking_number="TEST0012345",
                           canonical_status="ready_for_pickup",pickup_code="D-07",latest_time="2026-12-25 10:00")]))
            detail=dict(mail_no="TEST0012345",timeline=[TrackingEvent("2026-12-25 11:00","本人已签收")])
            with patch.object(CainiaoClient,"_async_detail",return_value=detail):
                await fresh.request("timeline",{"id":"demo","parcel":"p"},"fixture")
            second=web.AppRunner(build(fresh,hashlib.sha256(os.urandom(32)).hexdigest(),"127.0.0.1",18445))
            await second.setup()
            await web.TCPSite(second,"127.0.0.1",0,ssl_context=tls(Path(other),"127.0.0.1")).start()
            replacement={"url":"https://127.0.0.1:"+str(second.addresses[0][1]),"token":fresh.bridge.issue(True,completed_days=-1)["key"]}
            from bridge_api import bridge_zip
            bundle=Path(temp)/"bridge.zip"
            bundle.write_bytes(bridge_zip())
            process=await asyncio.create_subprocess_exec(sys.argv[1],"-B",__file__,"core",str(bundle),stdin=asyncio.subprocess.PIPE)
            try:
                await asyncio.wait_for(process.communicate(json.dumps([payload,replacement]).encode()+b"\n"),100)
            finally:
                if process.returncode is None:
                    process.terminate()
                    await process.wait()
            assert process.returncode==0, process.returncode
        finally:
            if second is not None:
                await second.cleanup()
            await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(core() if sys.argv[1]=="core" else fixture())
