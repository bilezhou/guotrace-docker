"""Use an isolated Home Assistant test installation against a temporary HTTPS service."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import zipfile
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


async def core():
    settings = json.loads(sys.stdin.readline())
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
            assert len(entities)==16, len(entities)
            key = next(e.entity_id for e in entities if e.unique_id.endswith("_all_ready_for_pickup"))
            status = hass.states.get(key)
            assert status.state == "1", status.state
            assert status.attributes["parcels"][0]["pickup_code"]=="DEMO-123"
            print("HA",__version__,"TLS verification + config + sensors + pickup OK",flush=True)
            flow = await api.async_init("guotrace_bridge", context={"source":SOURCE_RECONFIGURE,"entry_id":entry.entry_id})
            result = await api.async_configure(flow["flow_id"],user_input=settings)
            assert result["type"]=="abort" and result["reason"]=="reconfigure_successful"
            await hass.async_block_till_done()
            assert hass.states.get(key).state=="1"
            assert await hass.config_entries.async_unload(entry.entry_id)
            print("Reconfigure and unload OK",flush=True)
        finally:
            await hass.async_stop(force=True)


async def fixture():
    sys.path.insert(0,str(ROOT))
    from aiohttp import web
    from server import Manager, build
    from vault import tls
    with tempfile.TemporaryDirectory() as temp:
        m=Manager(temp)
        m.store.put("demo",dict(id="demo", name="本地样例", site="jd", last=1234,
            enabled=False, state="ok", rows=[dict(parcel_id="test",title="样例",pickup_code="DEMO-123",
            canonical_status="ready_for_pickup",tracking_number="DEMO12345")]))
        runner=web.AppRunner(build(m,hashlib.sha256(os.urandom(32)).hexdigest(),"127.0.0.1",18445))
        await runner.setup()
        await web.TCPSite(runner,"127.0.0.1",0,ssl_context=tls(Path(temp),"127.0.0.1")).start()
        try:
            payload={"url":"https://127.0.0.1:"+str(runner.addresses[0][1]),"token":m.bridge.issue(True)["key"]}
            from bridge_api import bridge_zip
            bundle=Path(temp)/"bridge.zip"
            bundle.write_bytes(bridge_zip())
            process=await asyncio.create_subprocess_exec(sys.argv[1],"-B",__file__,"core",str(bundle),stdin=asyncio.subprocess.PIPE)
            try:
                await asyncio.wait_for(process.communicate(json.dumps(payload).encode()+b"\n"),100)
            finally:
                if process.returncode is None:
                    process.terminate()
                    await process.wait()
            assert process.returncode==0, process.returncode
        finally:
            await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(core() if sys.argv[1]=="core" else fixture())
