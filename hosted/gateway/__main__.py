"""python -m hosted.gateway.

THE ONLY PLACE THE WHOLE THING IS WIRED. Four sockets, one HTTP site, and two
loops: the idle loop (sweep.py) and the scheduler (scheduler.py, spec 026):

  127.0.0.1:<port>          the dashboard traffic, behind Caddy. The spec says
                            "listens on 127.0.0.1 only", and that is not a
                            default -- it is the reason the gateway is not on
                            the tenant bridge and a container cannot reach it.
  run/gateway/gateway.sock  what the proxy asks: whose token this is, to
                            post a container's Slack message, to make a
                            container's call to a connector, and to read
                            or draft in its person's mailbox, each with a
                            token only this process holds (internal.py).
  run/admin/admin.sock      tenant.sh, upgrade.sh --now and restore.sh.
  run/proxy/proxy.sock      NOT served here -- the gateway is its CLIENT.
                            With group D cut there is nothing on the other
                            end, read_spend answers None, and every tenant is
                            on free's turn limit. That is the spec's defined
                            state, not a failure mode.

NO ACCESS LOG, AND SILENCING IT TAKES A LINE. aiohttp's default access format
is `%a %t "%r" %s %b ...`, and `%r` is the raw request line -- query string
included. GET /auth/enter?code=<43 characters> would sit in the operator's log
file as a live hand-off for sixty seconds, which is the one credential this
deployment puts in a URL. hosted/gateway/app.py's _enter says the same thing
at the other end, and E1 handed the warning forward as "do not enable it".

Leaving it alone is NOT enough, which a smoke run of this module showed: the
default access logger propagates to the root logger, log.configure() sets the
root to INFO, and every request was written with its query. So build_runner
passes access_log=None, and test_gateway.py drives both runners and reads the
difference. If an access log is ever wanted, it needs a format that drops the
query, not a default that keeps it.
"""

from __future__ import annotations

import asyncio
import os
import time

import aiohttp
from aiohttp import web

from hosted import log
from hosted.core import idle, quota
from hosted.gateway import admin, internal
from hosted.gateway.app import Gateway
from hosted.gateway.config import config_from_env
from hosted.gateway.connect import Connect, VendorApi
from hosted.gateway.connect_mcp import McpRelay
from hosted.gateway.container_api import ContainerApi
from hosted.gateway.forward import ContainerForwarder
from hosted.gateway.identity import JwksVerifier
from hosted.gateway.launch import Launcher
from hosted.gateway.mail import GmailApi, Mail
from hosted.gateway.memory_keys import WakuMemoryKeys
from hosted.gateway.scheduler import TICK_SECONDS, Scheduler
from hosted.gateway.secretbox import SecretBox
from hosted.gateway.slack import EVENTS_PATH, SlackApi, SlackRoutes
from hosted.gateway.spawner_client import SpawnerClient
from hosted.gateway.store import ControlDb
from hosted.gateway.sweep import IdleLoop
from hosted.gateway.team_homes import PATH as TEAM_HOMES_PATH
from hosted.gateway.team_homes import HomeKeys, TeamHomeRoutes

_LOG = log.get(__name__)


def build_runner(app: web.Application) -> web.AppRunner:
    """The gateway's AppRunner, with the access log off.

    A named function and not a keyword argument buried in main(), because it
    is the one line in this module a test can drive: main() runs until the
    process is killed, and the thing worth pinning is which runner the process
    builds. See this module's docstring for what the default writes.
    """
    return web.AppRunner(app, access_log=None)


async def main() -> None:
    log.configure()
    config = config_from_env(os.environ)
    plans = quota.plans_from_env(os.environ)
    store = ControlDb(config.control_db)
    spawner = SpawnerClient(config.spawner_socket)
    fleet = idle.Fleet(time.time, config.max_running, config.idle_seconds)
    verifier = JwksVerifier(jwks_url=config.supabase_jwks_url,
                            issuer=config.supabase_issuer,
                            audience=config.supabase_audience)
    turns = quota.TurnWindow(time.time)
    async with aiohttp.ClientSession(auto_decompress=False) as session:
        # Spec 026: the two requests the gateway itself makes to a container.
        # The Launcher asks a container what work it has left before an idle
        # stop, and the scheduler hands a tenant's waiting events over.
        containers = ContainerApi(session)
        # Spec 032: what seals and opens a team's Waku Memory key. It needs
        # the key that seals a Slack token; without one no team home exists.
        home_keys = (HomeKeys(store, SecretBox(config.connect_key))
                     if config.connect_key is not None else None)
        launcher = Launcher(store=store, spawner=spawner, fleet=fleet,
                            containers=containers, home_keys=home_keys)
        forwarder = ContainerForwarder(
            launcher=launcher, turns=turns, plans=plans,
            proxy_socket=config.proxy_socket, session=session)
        # Spec 026 A3, built before the Gateway because a Slack mention asks
        # it for a tick. It works while containers are stopped: it starts a
        # tenant that has an event waiting or a timer due.
        scheduler = Scheduler(store=store, launcher=launcher, containers=containers)
        # Spec 026 C: the public Slack app. Off, with the reason in the log,
        # until config/gateway.env has all four Slack values.
        slack = None
        if config.slack is not None:
            slack = SlackRoutes(settings=config.slack, apex_host=config.apex_host,
                                store=store, api=SlackApi(session), wake=scheduler.kick)
            _LOG.info("Slack: on. Events at https://%s%s", config.apex_host, EVENTS_PATH)
            # Says in the log, and on each person's setup page, when the key
            # in gateway.env does not open the tokens control.db holds. It
            # never raises.
            slack.check_tokens()
        else:
            _LOG.warning("Slack: off, its routes answer 503: %s", config.slack_problem)
        # Spec 029: sign-in to Notion and Linear. It needs the key that seals
        # a token and nothing a person copies from a vendor's settings page:
        # the gateway registers itself with each vendor at the first sign-in.
        # GitHub is the exception (group F): it is offered only with the
        # client id and secret of a GitHub App, from gateway.env.
        connectors = connector_relay = mail = None
        if config.connect_key is not None:
            connectors = Connect(key=config.connect_key, apex_host=config.apex_host,
                                 store=store, api=VendorApi(session),
                                 clients=config.connect_clients)
            # Spec 029 B: the relay makes a container's calls with the tokens
            # Connect keeps. When a person's connectors change, the vendor
            # session kept for them is dropped and their running container's
            # mcp.json is written again.
            connector_relay = McpRelay(connect=connectors, session=session,
                                       apex_host=config.apex_host)

            # Spec 031 A: a container's mail calls, made with the Google
            # token Connect keeps. Built only with the Google client's two
            # values: without them Gmail is not a connector here.
            if "gmail" in connectors.vendors:
                mail = Mail(connect=connectors, api=GmailApi(session),
                            apex_host=config.apex_host, store=store)

            async def connectors_changed(tenant_id: str, server: str) -> None:
                connector_relay.forget(tenant_id, server)
                if mail is not None and server == "gmail":
                    # A new sign-in may be to another mailbox.
                    mail.forget(tenant_id)
                    return
                await launcher.reprovision(tenant_id)

            connectors.on_change = connectors_changed
            _LOG.info("connectors: on (%s)", ", ".join(connectors.vendors))
            if "github" not in connectors.vendors:
                _LOG.info("connectors: GitHub is not offered: %s", config.github_problem)
            if "gmail" not in connectors.vendors:
                _LOG.info("connectors: Gmail is not offered: %s", config.google_problem)
        else:
            _LOG.warning("connectors: off, their routes answer 503: %s",
                         config.connect_problem)
        # Spec 032: the home of a team space's agent. It needs the secret
        # waku.one's calls carry, and the key that seals what control.db must
        # not hold in the clear: a team's Waku Memory key is one such value.
        homes = None
        if config.platform_secret and home_keys is not None:
            homes = TeamHomeRoutes(
                secret=config.platform_secret, apex_host=config.apex_host, store=store,
                keys=home_keys, now=time.time)
            _LOG.info("team homes: on. waku.one calls https://%s%s",
                      config.apex_host, TEAM_HOMES_PATH)
        else:
            _LOG.warning("team homes: off, their routes answer 503: %s",
                         config.platform_problem if not config.platform_secret
                         else config.connect_problem)
        gateway = Gateway(config=config, store=store, launcher=launcher,
                          verifier=verifier, forward=forwarder, turns=turns,
                          plans=plans,
                          memory_keys=WakuMemoryKeys(session, config.supabase_audience),
                          slack=slack, connect=connectors, team_homes=homes,
                          mail_files=mail.files if mail is not None else None)
        # Adopt what is already running before the first request arrives, so
        # no container is orphaned and every idle timer starts fresh.
        try:
            adopted = await launcher.resync()
            _LOG.info("adopted %s running tenant containers", len(adopted))
        except OSError as exc:
            _LOG.warning("the spawner did not answer at startup: %s", exc)
        # The proxy asks two things on this socket: whose token this is, and,
        # for a container's outgoing Slack message, to post it (spec 026 C3).
        token_server = await internal.serve_token_lookup(
            config.gateway_socket, store,
            slack_send=slack.relay.send if slack is not None else None,
            slack_history=slack.history.read if slack is not None else None,
            connect=connector_relay,
            mail=mail.handle if mail is not None else None,
            mail_files=mail.files if mail is not None else None,
            memory_key=home_keys.memory_key if home_keys is not None else None)
        admin_server = await admin.serve_admin(config.admin_socket, gateway)
        runner = build_runner(gateway.build())
        await runner.setup()
        site = web.TCPSite(runner, config.bind_host, config.port)
        await site.start()
        _LOG.info("gateway listening on %s:%s for %s",
                  config.bind_host, config.port, config.apex_host)
        # Spec 001 E4. Started after the startup resync, so every adopted
        # container already has a fresh idle clock when the first sweep runs.
        # The control directory is on the /srv/waku filesystem, which is the
        # one the disk warning is about.
        idle_loop = asyncio.create_task(
            IdleLoop(launcher, disk_path=config.control_db.parent).run())
        _LOG.info("idle loop: stopping containers after %s minutes idle",
                  config.idle_seconds // 60)
        scheduler_loop = asyncio.create_task(scheduler.run())
        _LOG.info("scheduler: waking tenants for events and timers every %s seconds",
                  TICK_SECONDS)
        try:
            await asyncio.Event().wait()
        finally:
            scheduler_loop.cancel()
            idle_loop.cancel()
            await runner.cleanup()
            for server in (token_server, admin_server):
                server.close()
                await server.wait_closed()
            store.close()


if __name__ == "__main__":
    asyncio.run(main())
