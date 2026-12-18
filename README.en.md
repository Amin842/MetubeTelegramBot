# Telegram Bot for MeTube

[Português](README.md) · [English](README.en.md)

> **Project disclaimer**
>
> I am not a programmer and have basic knowledge in this area. This application was developed almost entirely with artificial intelligence (AI). I recommend reviewing the configuration and testing the project in your own environment before using it.

## Overview

The bot receives links through Telegram, requests downloads from [MeTube](https://github.com/alexta69/metube), and sends temporary HTTPS links to the files. [Tailscale Funnel](https://tailscale.com/docs/features/tailscale-funnel) allows users to download files even when they are outside the Tailscale network.

The project was prepared for Docker Compose on Umbrel. It can also be used on other Linux servers with Docker when the network, volumes, and Tailscale are configured. MeTube and Tailscale are installed separately.

### Table of contents

- [How it works](#how-it-works)
- [Requirements](#requirements)
- [Installation and configuration](#installation-and-configuration)
- [Using Telegram](#using-telegram)
- [Commands](#commands)
- [Operation and maintenance](#operation-and-maintenance)
- [Security](#security)
- [Troubleshooting](#troubleshooting)
- [Project structure](#project-structure)
- [Publishing on GitHub](#publishing-on-github)
- [References](#references)

## How it works

1. An authorized chat sends a video link.
2. The bot requests the download from the MeTube API and monitors the task history.
3. MeTube saves the file in the shared directory. The bot identifies the file and converts it if needed when `mp4` is requested.
4. The bot generates a signed link valid for 24 hours.
5. The download server validates the signature and expiration before serving the file through Funnel.

The link expires 24 hours after it is created. Downloading the file does not renew or shorten that period. The file remains in the server directory until it is removed.

Access is controlled by the Telegram **chat** ID. Unauthorized chats are ignored. The administrator is defined in a local file and can authorize or revoke other chats.

## Requirements

- A Linux server with Docker and Docker Compose v2, terminal access, and permission to run Docker.
- MeTube installed, with its API accessible from the bot container and its download directory available on the host.
- Tailscale installed and connected to your network, with permission to enable Funnel, MagicDNS, and HTTPS.
- A Telegram account and a bot created through [BotFather](https://t.me/BotFather), with its token.
- Internet access for Telegram and video sources.
- Disk space and appropriate permissions for the shared directory and local `data` directory.
- A Bash terminal with Git, curl, OpenSSL, and a text editor for the example commands.

The bot image includes FFmpeg and FFprobe. Video conversions can consume substantial CPU time and additional disk space.

## Installation and configuration

### 1. Download the project

Replace the placeholders with the repository details.

```bash
git clone https://github.com/YOUR_USERNAME/YOUR_REPOSITORY.git
cd YOUR_REPOSITORY
```

You can also download and extract the ZIP. Run the following commands from the directory containing `docker-compose.yml`.

### 2. Check MeTube and the Docker network

List the containers and networks.

```bash
sudo docker ps --format 'table {{.Names}}\t{{.Ports}}'
sudo docker network ls
```

Replace the name below with the actual MeTube container name.

```bash
METUBE_CONTAINER="your-metube-container"
sudo docker inspect "$METUBE_CONTAINER" --format '{{range $name, $net := .NetworkSettings.Networks}}{{println $name $net.IPAddress}}{{end}}'
sudo docker inspect "$METUBE_CONTAINER" --format '{{json .Config.ExposedPorts}}'
sudo docker inspect "$METUBE_CONTAINER" --format '{{range .Mounts}}{{println .Source "->" .Destination}}{{end}}'
```

Note the network, the API's internal port, and the host source path mounted at `/downloads`. The bot and download server need access to this same directory.

Compose connects the bot to the external network `umbrel_main_network`. On Umbrel, check that the network exists and MeTube is connected to it. Set `METUBE_URL` to the container name and internal port, for example `http://CONTAINER_NAME:8081`. The port shown in the browser may be different.

On another Linux server, one option is to create a network with the name expected by Compose and connect MeTube to it.

```bash
sudo docker network create umbrel_main_network
sudo docker network connect umbrel_main_network "$METUBE_CONTAINER"
```

Create the network only if it does not already exist. If MeTube is recreated, you may need to reconnect it or configure the network in MeTube's own Compose file. Another option is to adjust this project's `networks` section to use an existing network. If the API is published on the host, you can remove the external network reference and use `http://host.docker.internal:PUBLISHED_PORT`.

### 3. Configure Tailscale Funnel

Funnel makes an endpoint accessible over the internet. Forward the local port of the **download server**. Keep the MeTube API, Umbrel dashboard, and bot outside Funnel.

1. In the [Tailscale admin console](https://login.tailscale.com/admin), confirm that the server is connected. Enable MagicDNS and HTTPS certificates in the network's DNS settings if needed.
2. In **Access controls**, allow the `funnel` attribute in `nodeAttrs` for the appropriate device. The CLI may offer an approval link on first use. To edit the policy manually, preserve the existing rules and incorporate an entry like this.

```json
{
  "nodeAttrs": [
    {
      "target": ["ACCOUNT_EMAIL"],
      "attr": ["funnel"]
    }
  ]
}
```

Replace the placeholder with the device owner's user identity. This entry permits the devices owned by that user. To limit access, use an approved device tag as the target. If `nodeAttrs` already exists, append the entry to the existing list. Avoid duplicating the key. Changing the policy requires appropriate administrative permission.

3. Choose a free local port, such as 8090, and use the same value in `DOWNLOAD_HTTP_PORT`. Check for an existing Serve or Funnel configuration before changing the HTTPS port.

If Tailscale is installed directly on the host, run

```bash
sudo tailscale serve status
sudo tailscale funnel status
sudo tailscale funnel --bg 8090
sudo tailscale funnel status
```

If Tailscale runs in a container using **host** networking, replace the name below with the actual container name.

```bash
TAILSCALE_CONTAINER="your-tailscale-container"
sudo docker inspect "$TAILSCALE_CONTAINER" --format '{{.HostConfig.NetworkMode}}'
sudo docker exec "$TAILSCALE_CONTAINER" tailscale serve status
sudo docker exec "$TAILSCALE_CONTAINER" tailscale funnel status
sudo docker exec "$TAILSCALE_CONTAINER" tailscale funnel --bg 8090
sudo docker exec "$TAILSCALE_CONTAINER" tailscale funnel status
```

If the network is not `host`, the address local to the container may differ from the host. Configure connectivity before forwarding the port. If the default HTTPS port is already in use, choose a free supported public port such as 8443 with `funnel --bg --https=8443 8090`. In that case, include `:8443` in the public URL. Funnel supports public ports 443, 8443, and 10000.

Open the Tailscale approval link if prompted. Copy the displayed HTTPS URL into `PUBLIC_DOWNLOAD_BASE_URL` without `/files`, parameters, or additional paths. The service will be available once the download server is running.

The `--bg` option keeps the configuration across Tailscale restarts. See the [CLI documentation](https://tailscale.com/docs/reference/tailscale-cli/funnel) before changing or disabling an existing forwarding rule.

### 4. Prepare the local files

Copy the templates **only on the first installation**.

```bash
cp -n .env.example .env
cp -n data/authorized_chats.example.json data/authorized_chats.json
nano .env
```

Fill in the variables in `.env`.

| Variable | Configuration |
| --- | --- |
| `BOT_TOKEN` | Token provided by BotFather. Keep it secret. |
| `METUBE_URL` | MeTube API URL accessible from the bot container, without `/history`. |
| `METUBE_DOWNLOADS_HOST_PATH` | Absolute host path of the volume MeTube uses as `/downloads`. |
| `DOWNLOAD_HTTP_PORT` | Local download server port, matching the port forwarded by Funnel. |
| `PUBLIC_DOWNLOAD_BASE_URL` | Base HTTPS URL provided by Funnel, without a path or parameters. |
| `DOWNLOAD_LINK_SECRET` | Random secret of at least 32 bytes used to sign links. |
| `DOWNLOAD_UID` and `DOWNLOAD_GID` | Numeric UID and GID used by the bot container. Both default to 1000. |
| `CLEANUP_AFTER_DAYS` | Minimum age in days for monthly video cleanup. Defaults to 30. |
| `LOG_LEVEL` | Logging level, such as `INFO` or `WARNING`. |

Generate the secret locally with

```bash
openssl rand -hex 32
```

Copy the result into `DOWNLOAD_LINK_SECRET`. Do not reuse the Telegram token as the secret. Keep `.env` out of the repository, messages, and screenshots.

Edit the authorizations.

```bash
nano data/authorized_chats.json
```

The template deliberately contains invalid zeros. Replace them with the administrator's actual numeric chat ID and include the same ID in `authorized_chat_ids`. Add other authorized IDs to the list if desired. Do not put quotation marks around the numbers.

The administrator is defined by `admin_chat_id`. The bot has no command to change it or revoke its authorization. A private chat is recommended for the administrator. In a group, authorization applies to the entire chat and members can run the commands permitted for that chat.

#### Finding a chat ID

One option is to use the official `getUpdates` API. If the bot is already running, stop it first and send a new message to it. In Bash, read the token without saving it in the terminal history.

```bash
read -r -s -p "Bot token: " BOT_TOKEN
echo
curl -fsS "https://api.telegram.org/bot$BOT_TOKEN/getUpdates"
unset BOT_TOKEN
```

Look for `message.chat.id` in the response. It may contain private messages and data, so do not share it. Do not use `getUpdates` while the bot is polling. If there are no updates, send another message and try again.

### 5. Set permissions

The user configured in `DOWNLOAD_UID` and `DOWNLOAD_GID` must be able to read and write in the download directory and create, replace, and remove files inside `data`. The download server runs with UID 10001 and needs to read files and traverse the shared directories. MeTube also needs write access.

Adjust ownership, groups, or ACLs for your system. For the local authorization directory, if the bot uses UID and GID 1000, for example

```bash
sudo chown 1000:1000 data data/authorized_chats.json
sudo chmod 750 data
sudo chmod 640 data/authorized_chats.json
```

Use the values for your environment. Avoid granting write access to everyone and check ownership of the shared directory.

### 6. Start and verify

From the directory containing `docker-compose.yml`, run

```bash
sudo docker compose config --quiet
sudo docker compose up -d --build
sudo docker compose ps
sudo docker compose logs --tail=50 telegram-bot download-server
```

Silent validation avoids displaying the interpolated contents of `.env`. The services should be running. To test the MeTube API without printing the download history

```bash
sudo docker compose exec telegram-bot python -c 'import os,json,urllib.request; u=os.environ["METUBE_URL"].rstrip()+"/history"; r=urllib.request.urlopen(u,timeout=10); print("HTTP",r.status,"Valid JSON",isinstance(json.load(r),dict))'
```

The expected result is HTTP 200 and valid JSON. Send a video link from an authorized chat and open the returned link. Also test outside the Tailscale network, for example using mobile data. Access to `/files/` without a valid signature should fail.

## Using Telegram

Send the video address as a message. Format suffixes are separate words after the address, separated by a space.

| Message | Behavior |
| --- | --- |
| `https://example.com/video` | Requests MP4 from MeTube. If it returns another format, the bot sends the link to that file without further conversion. |
| `https://example.com/video mp4` | Requests MP4 from MeTube. If the final file is not an MP4 container, the bot uses FFmpeg to convert it before sending the link. |
| `https://example.com/video mp3` | Requests audio-only MP3 from MeTube at 320 kbps. MeTube handles audio processing. |

**Use `mp4` sparingly.** Conversion can consume substantial CPU time, take a while, and require extra disk space. Send only the link when the final format is unimportant. The bot serializes additional MP4 conversions to reduce simultaneous load. When needed, conversion preserves resolution and uses H.264/AAC. A file already recognized as MP4 is sent without re-encoding.

## Commands

| Command | Permission | Function |
| --- | --- | --- |
| `/comandos` | Authorized chat | Lists commands and their descriptions. |
| `/sou_admin` | Authorized chat | Reports whether the current chat is the administrator. |
| `/autorizar ID` | Administrator | Adds an ID and saves its authorization locally. |
| `/revogar ID` | Administrator | Revokes a chat's authorization. The administrator cannot be revoked. |
| `/avisar mensagem` | Administrator | Sends an announcement to authorized chats. |
| `/limpar` | Authorized chat | Asks for confirmation before deleting videos found in the shared directory. |

The `/limpar` confirmation expires after 10 minutes. Manual deletion includes recent videos and can affect videos not requested through the bot. Audio files and hidden MeTube state are preserved. Deletion is permanent.

Changes made with `/autorizar` and `/revogar` are saved in `data/authorized_chats.json` and persist after restarts. To edit the file manually, stop the bot first and start it again to reload the authorizations.

### Show commands in the Telegram menu

In BotFather, use `/setcommands`, select the bot, and send the list below. Menu command names are written without the leading slash. The BotFather list is independent of `/comandos`.

```text
comandos - List available commands
sou_admin - Check whether this chat is the administrator
autorizar - Authorize a chat (administrator)
revogar - Revoke a chat (administrator)
avisar - Send an announcement to chats (administrator)
limpar - Request video deletion
```

## Operation and maintenance

### Automatic cleanup

On the first day of each month at 03:00 UTC, while the bot is running, automatic cleanup removes recognized video files older than `CLEANUP_AFTER_DAYS` based on their modification time. Audio files such as MP3 are not removed. If the bot is stopped at that time, cleanup waits until the next scheduled run. Back up important files.

### Restart and update

To restart the bot without rebuilding the image

```bash
sudo docker compose restart telegram-bot
```

After changing code or dependencies, rebuild the images

```bash
sudo docker compose up -d --build
```

After changing `.env` or Compose, recreate the affected services to apply the configuration

```bash
sudo docker compose up -d --force-recreate telegram-bot download-server
```

To stop the services and view logs

```bash
sudo docker compose stop
sudo docker compose logs --tail=50 telegram-bot download-server
```

Downloads and `data` are host volumes and remain after the containers stop. When updating the project, preserve `.env` and `data/authorized_chats.json`.

## Security

- Funnel is public. Anyone with a valid link can share it or download the file until it expires. Revoking a chat does not invalidate links already issued.
- The HMAC signature binds the path and expiration to the secret. The server rejects invalid links, prevents paths outside the shared directory, and provides no file listing or administrative commands.
- If a leak is suspected, generate a new `DOWNLOAD_LINK_SECRET`, update `.env`, and recreate both services. This invalidates previous links.
- The HTTP port is published only on loopback. Do not open it on the router or forward Funnel to the MeTube API or administrative services.
- Restrict access to `.env`, the authorization JSON, and logs. Signed links, tokens, and IDs can be sensitive.
- Use the service only to download content you are authorized to access and respect the terms of the source services.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| JSON parsing error or HTML API response | Check that `METUBE_URL` points to the actual MeTube API. Test `/history` as shown above. An HTML page usually indicates an incorrect address or port. |
| `ClientConnectorError` | Check the container name, internal port, shared network, and whether MeTube is running. |
| MeTube finishes without reporting the file | Check that `METUBE_DOWNLOADS_HOST_PATH` matches MeTube's actual volume and that the bot can access the files. Review MeTube logs. |
| Link returns 404 | Check whether the file still exists, the link has expired, the secret changed, and Funnel points to the correct local port. Invalid links return 404. |
| Funnel does not work | Check Funnel status, MagicDNS, HTTPS, `nodeAttrs`, the public URL, and the loopback port. If Tailscale runs in a container, check `host` networking. |
| Bot does not respond | Check `BOT_TOKEN`, the chat ID in the JSON file, permissions, and logs. Unauthorized chats are ignored. |
| Cannot save authorization or delete a video | Check ownership, groups, and permissions for `data` and the shared directory. |
| Conversion is slow or fails | Check CPU usage, free space, and bot logs. Avoid `mp4` when conversion is unnecessary. |

Do not publish logs or configuration without removing secrets, signed links, and personal information.

## Project structure

| File | Function |
| --- | --- |
| `bot.py` | Receives messages, controls authorizations, calls MeTube, monitors tasks, prepares MP4 when requested, and generates signed links. |
| `file_server.py` | Serves files over local HTTP after validating the signature, expiration, and path. |
| `docker-compose.yml` | Defines the `telegram-bot` and `download-server` services, networks, ports, and volumes. |
| `Dockerfile` and `requirements.txt` | Define the Python image and its dependencies. |
| `.env.example` | Configuration template without credentials. |
| `data/authorized_chats.example.json` | Authorization template for the first installation. |
| `data/authorized_chats.json` | Local authorization file updated by bot commands. Do not publish it. |

### Main code functions

| Function | Responsibility |
| --- | --- |
| `load_chat_authorizations` and `save_chat_authorizations` | Load and save the local list of authorized chats. |
| `extract_video_request` | Identifies the URL and optional format suffix. |
| `queue_and_wait` | Submits the request to MeTube, monitors history, and responds with the result. |
| `find_media_files` | Finds the final file by its unique prefix when history points to a temporary name. |
| `convert_video_to_mp4` | Converts with FFmpeg when `mp4` requires an MP4 container and the file is not already MP4. |
| `file_download_url` and `valid_download_token` | Generate and validate link signatures and expiration. |
| `monthly_cleanup_loop` and `delete_video_files` | Schedule monthly cleanup and remove selected videos. |

## Publishing on GitHub

`.env` and `data/authorized_chats.json` are local files ignored by Git. The JSON template contains invalid placeholders to replace. Do not upload downloads, tokens, real IDs, or signed links to the repository.

Before the first commit, check the status and ignore rules

```bash
git status --short
git check-ignore -v .env data/authorized_chats.json
```

Git ignore rules do not protect files uploaded manually through the GitHub interface. If a secret has already been published, rotate it and remove it from the history as needed.

## References

- [MeTube](https://github.com/alexta69/metube)
- [MeTube API integration](https://github.com/alexta69/metube/wiki/Sending-links-to-MeTube)
- [Telegram Bot API](https://core.telegram.org/bots/api)
- [Tailscale Funnel](https://tailscale.com/docs/features/tailscale-funnel)
- [Tailscale policy file](https://tailscale.com/docs/reference/syntax/policy-file)
- [Docker Compose](https://docs.docker.com/compose/)
