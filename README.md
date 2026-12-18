# Bot Telegram para MeTube

[Português](README.md) · [English](README.en.md)

> **Aviso sobre o projeto**
>
> Não sou programador e tenho conhecimentos básicos na área. Esta aplicação foi desenvolvida praticamente 100% com inteligência artificial (IA). Recomendo revisar a configuração e testar o projeto no seu próprio ambiente antes de utilizá-lo.

## Visão geral

O bot recebe links pelo Telegram, solicita downloads ao [MeTube](https://github.com/alexta69/metube) e envia links HTTPS temporários para os arquivos. O [Tailscale Funnel](https://tailscale.com/docs/features/tailscale-funnel) permite baixar os arquivos mesmo fora da rede Tailscale.

O projeto foi preparado para Docker Compose no Umbrel. Também pode ser usado em outros servidores Linux com Docker, desde que a rede, os volumes e o Tailscale sejam configurados. O MeTube e o Tailscale são instalados separadamente.

### Índice

- [Como funciona](#como-funciona)
- [Requisitos](#requisitos)
- [Instalação e configuração](#instalação-e-configuração)
- [Uso no Telegram](#uso-no-telegram)
- [Comandos](#comandos)
- [Operação e manutenção](#operação-e-manutenção)
- [Segurança](#segurança)
- [Solução de problemas](#solução-de-problemas)
- [Estrutura do projeto](#estrutura-do-projeto)
- [Publicação no GitHub](#publicação-no-github)
- [Referências](#referências)

## Como funciona

1. Um chat autorizado envia o link de um vídeo.
2. O bot solicita o download à API do MeTube e acompanha o histórico da tarefa.
3. O MeTube salva o arquivo na pasta compartilhada. O bot identifica o arquivo e, quando solicitado com `mp4`, converte-o se necessário.
4. O bot gera um link assinado válido por 24 horas.
5. O servidor de download valida a assinatura e o prazo antes de entregar o arquivo pelo Funnel.

O link expira 24 horas após ser criado. Baixar o arquivo não renova nem encurta esse prazo. O arquivo continua na pasta do servidor até ser removido.

O acesso é controlado pelo ID do **chat** do Telegram. Chats não autorizados são ignorados. O administrador é definido em um arquivo local e pode autorizar ou revogar outros chats.

## Requisitos

- Servidor Linux com Docker e Docker Compose v2, acesso ao terminal e permissão para executar Docker.
- MeTube instalado, com API acessível pelo contêiner do bot e pasta de downloads disponível no host.
- Tailscale instalado e conectado à sua rede, com permissão para habilitar Funnel, MagicDNS e HTTPS.
- Conta Telegram e bot criado pelo [BotFather](https://t.me/BotFather), com o token correspondente.
- Internet para acessar o Telegram e as fontes dos vídeos.
- Espaço em disco e permissões adequadas para a pasta compartilhada e o diretório local `data`.
- Para os comandos de exemplo, terminal Bash com Git, curl, OpenSSL e um editor de texto.

A imagem do bot inclui FFmpeg e FFprobe. Conversões de vídeo podem consumir bastante CPU e espaço adicional.

## Instalação e configuração

### 1. Baixe o projeto

Substitua os marcadores pelos dados do repositório.

```bash
git clone https://github.com/SEU_USUARIO/SEU_REPOSITORIO.git
cd SEU_REPOSITORIO
```

Também é possível baixar e extrair o ZIP. Execute os próximos comandos na pasta que contém `docker-compose.yml`.

### 2. Confira o MeTube e a rede Docker

Liste os contêineres e as redes.

```bash
sudo docker ps --format 'table {{.Names}}\t{{.Ports}}'
sudo docker network ls
```

Substitua o nome abaixo pelo nome real do contêiner do MeTube.

```bash
METUBE_CONTAINER="nome-do-container-metube"
sudo docker inspect "$METUBE_CONTAINER" --format '{{range $name, $net := .NetworkSettings.Networks}}{{println $name $net.IPAddress}}{{end}}'
sudo docker inspect "$METUBE_CONTAINER" --format '{{json .Config.ExposedPorts}}'
sudo docker inspect "$METUBE_CONTAINER" --format '{{range .Mounts}}{{println .Source "->" .Destination}}{{end}}'
```

Anote a rede, a porta interna da API e o caminho de origem do volume montado em `/downloads`. Bot e servidor de download precisam acessar esse mesmo diretório.

O Compose conecta o bot à rede externa `umbrel_main_network`. No Umbrel, confirme que a rede existe e que o MeTube está conectado a ela. Use o nome do contêiner e a porta interna na variável `METUBE_URL`, por exemplo `http://NOME_DO_CONTAINER:8081`. A porta exibida no navegador pode ser diferente.

Em outro servidor Linux, uma opção é criar uma rede com o nome esperado pelo Compose e conectar o MeTube a ela.

```bash
sudo docker network create umbrel_main_network
sudo docker network connect umbrel_main_network "$METUBE_CONTAINER"
```

Crie a rede somente se ela ainda não existir. Se o MeTube for recriado, pode ser necessário reconectá-lo ou configurar a rede no Compose do próprio MeTube. Outra opção é ajustar a seção `networks` deste projeto para uma rede existente. Se a API estiver publicada no host, é possível remover a referência à rede externa e usar `http://host.docker.internal:PORTA_PUBLICADA`.

### 3. Configure o Tailscale Funnel

O Funnel torna um endpoint acessível pela internet. Encaminhe a porta local do **servidor de download**. Preserve a API do MeTube, o painel do Umbrel e o bot fora do Funnel.

1. No [console do Tailscale](https://login.tailscale.com/admin), confirme que o servidor está conectado. Habilite MagicDNS e certificados HTTPS nas configurações de DNS da rede, se necessário.
2. Em **Access controls**, permita o atributo `funnel` em `nodeAttrs` para o dispositivo apropriado. O CLI pode oferecer um link de aprovação na primeira execução. Para editar a política manualmente, preserve as regras existentes e incorpore uma entrada como esta.

```json
{
  "nodeAttrs": [
    {
      "target": ["EMAIL_DA_CONTA"],
      "attr": ["funnel"]
    }
  ]
}
```

Substitua o marcador pelo usuário proprietário do dispositivo. Essa entrada autoriza os dispositivos desse usuário. Para limitar o acesso, use uma tag aprovada na política como alvo. Se `nodeAttrs` já existir, acrescente a entrada à lista existente. Evite duplicar a chave. Alterar a política exige permissão administrativa adequada.

3. Escolha uma porta local livre, como 8090, e use o mesmo valor em `DOWNLOAD_HTTP_PORT`. Confira se já existe uma configuração de Serve ou Funnel antes de alterar a porta HTTPS.

Se o Tailscale estiver instalado diretamente no host, execute

```bash
sudo tailscale serve status
sudo tailscale funnel status
sudo tailscale funnel --bg 8090
sudo tailscale funnel status
```

Se o Tailscale estiver em um contêiner com rede **host**, substitua o nome abaixo pelo nome real do contêiner.

```bash
TAILSCALE_CONTAINER="nome-do-container-tailscale"
sudo docker inspect "$TAILSCALE_CONTAINER" --format '{{.HostConfig.NetworkMode}}'
sudo docker exec "$TAILSCALE_CONTAINER" tailscale serve status
sudo docker exec "$TAILSCALE_CONTAINER" tailscale funnel status
sudo docker exec "$TAILSCALE_CONTAINER" tailscale funnel --bg 8090
sudo docker exec "$TAILSCALE_CONTAINER" tailscale funnel status
```

Se a rede não for `host`, o endereço local dentro do contêiner pode ser diferente do host. Configure a conectividade antes de encaminhar a porta. Se a porta HTTPS padrão já estiver em uso, escolha uma porta pública compatível e livre, como 8443, com `funnel --bg --https=8443 8090`. A URL pública deverá incluir `:8443` nesse caso. O Funnel aceita as portas públicas 443, 8443 e 10000.

Abra o link de aprovação do Tailscale se solicitado. Copie a URL HTTPS exibida para `PUBLIC_DOWNLOAD_BASE_URL`, sem `/files`, parâmetros ou caminhos adicionais. O serviço ficará disponível quando o servidor de download estiver em execução.

A opção `--bg` mantém a configuração após reinicializações do Tailscale. Consulte a [documentação do CLI](https://tailscale.com/docs/reference/tailscale-cli/funnel) antes de alterar ou desativar um encaminhamento existente.

### 4. Prepare os arquivos locais

Copie os modelos **somente na primeira instalação**.

```bash
cp -n .env.example .env
cp -n data/authorized_chats.example.json data/authorized_chats.json
nano .env
```

Preencha as variáveis em `.env`.

| Variável | Configuração |
| --- | --- |
| `BOT_TOKEN` | Token fornecido pelo BotFather. Mantenha-o em segredo. |
| `METUBE_URL` | URL da API do MeTube acessível pelo contêiner do bot, sem `/history`. |
| `METUBE_DOWNLOADS_HOST_PATH` | Caminho absoluto no host do volume usado pelo MeTube como `/downloads`. |
| `DOWNLOAD_HTTP_PORT` | Porta local do servidor de download, igual à encaminhada pelo Funnel. |
| `PUBLIC_DOWNLOAD_BASE_URL` | URL HTTPS base fornecida pelo Funnel, sem caminho ou parâmetros. |
| `DOWNLOAD_LINK_SECRET` | Segredo aleatório de pelo menos 32 bytes para assinar links. |
| `DOWNLOAD_UID` e `DOWNLOAD_GID` | UID e GID numéricos usados pelo bot no contêiner. O padrão é 1000 para ambos. |
| `CLEANUP_AFTER_DAYS` | Idade mínima, em dias, para a limpeza mensal de vídeos. O padrão é 30. |
| `LOG_LEVEL` | Nível de log, como `INFO` ou `WARNING`. |

Gere o segredo localmente com

```bash
openssl rand -hex 32
```

Copie o resultado para `DOWNLOAD_LINK_SECRET`. Não reutilize o token do Telegram como segredo. Mantenha o `.env` fora do repositório e de mensagens ou capturas de tela.

Edite as autorizações.

```bash
nano data/authorized_chats.json
```

O modelo contém zeros inválidos de propósito. Substitua-os pelo ID numérico real do chat administrador e inclua o mesmo ID na lista `authorized_chat_ids`. Acrescente outros IDs autorizados, se desejar. Os números não devem estar entre aspas.

O administrador é definido em `admin_chat_id`. O bot não oferece comando para alterá-lo ou revogar sua autorização. Recomenda-se usar o chat privado do administrador. Em grupos, a autorização vale para o chat inteiro e seus membros podem executar os comandos permitidos a ele.

#### Como obter o ID do chat

Uma opção é usar a API oficial `getUpdates`. Se o bot já estiver rodando, pare-o primeiro e envie uma nova mensagem ao bot. No Bash, leia o token sem gravá-lo no histórico do terminal.

```bash
read -r -s -p "Token do bot: " BOT_TOKEN
echo
curl -fsS "https://api.telegram.org/bot$BOT_TOKEN/getUpdates"
unset BOT_TOKEN
```

Procure `message.chat.id` na resposta. Ela pode conter mensagens e dados privados, portanto não a compartilhe. Não use `getUpdates` ao mesmo tempo que o bot está em polling. Se não houver atualizações, envie outra mensagem e consulte novamente.

### 5. Ajuste as permissões

O usuário configurado em `DOWNLOAD_UID` e `DOWNLOAD_GID` precisa ler e escrever na pasta de downloads e criar, substituir e remover arquivos dentro de `data`. O servidor de download roda com UID 10001 e precisa ler os arquivos e atravessar os diretórios compartilhados. O MeTube também precisa gravar na pasta.

Ajuste proprietário, grupo ou ACLs conforme o sistema. Para o diretório local de autorizações, se o bot usar UID e GID 1000, por exemplo

```bash
sudo chown 1000:1000 data data/authorized_chats.json
sudo chmod 750 data
sudo chmod 640 data/authorized_chats.json
```

Use os valores do seu ambiente. Evite permissões de escrita para todos e confira a propriedade da pasta compartilhada.

### 6. Inicie e verifique

Na pasta que contém `docker-compose.yml`, execute

```bash
sudo docker compose config --quiet
sudo docker compose up -d --build
sudo docker compose ps
sudo docker compose logs --tail=50 telegram-bot download-server
```

A validação silenciosa evita exibir o conteúdo interpolado do `.env`. Os serviços devem aparecer em execução. Para testar a API do MeTube sem imprimir o histórico

```bash
sudo docker compose exec telegram-bot python -c 'import os,json,urllib.request; u=os.environ["METUBE_URL"].rstrip("/")+"/history"; r=urllib.request.urlopen(u,timeout=10); print("HTTP",r.status,"JSON válido",isinstance(json.load(r),dict))'
```

O resultado esperado é HTTP 200 e JSON válido. Envie um link pelo chat autorizado e abra o link retornado. Teste também fora da rede Tailscale, por exemplo usando dados móveis. Um acesso a `/files/` sem assinatura válida deve falhar.

## Uso no Telegram

Envie o endereço do vídeo como mensagem. Os sufixos são palavras separadas do endereço por um espaço.

| Mensagem | Comportamento |
| --- | --- |
| `https://exemplo.com/video` | Solicita MP4 ao MeTube. Se ele entregar outro formato, o bot envia o link desse arquivo sem conversão adicional. |
| `https://exemplo.com/video mp4` | Solicita MP4 ao MeTube. Se o arquivo final não for um contêiner MP4, o bot usa FFmpeg para convertê-lo antes de enviar o link. |
| `https://exemplo.com/video mp3` | Solicita ao MeTube somente áudio em MP3, com qualidade 320 kbps. O processamento de áudio fica a cargo do MeTube. |

**Use `mp4` com moderação.** A conversão pode consumir muita CPU, demorar e exigir espaço adicional. Envie apenas o link quando o formato final não for importante. O bot serializa as conversões adicionais de MP4 para reduzir a carga simultânea. A conversão mantém a resolução e usa H.264/AAC quando necessária. Um arquivo já reconhecido como MP4 é entregue sem recodificação.

## Comandos

| Comando | Permissão | Função |
| --- | --- | --- |
| `/comandos` | Chat autorizado | Lista os comandos e suas descrições. |
| `/sou_admin` | Chat autorizado | Informa se o chat atual é o administrador. |
| `/autorizar ID` | Administrador | Adiciona um ID e salva a autorização localmente. |
| `/revogar ID` | Administrador | Remove a autorização de um chat. O administrador não pode ser revogado. |
| `/avisar mensagem` | Administrador | Envia um aviso aos chats autorizados. |
| `/limpar` | Chat autorizado | Mostra uma confirmação para apagar os vídeos encontrados na pasta compartilhada. |

A confirmação de `/limpar` expira após 10 minutos. A exclusão manual inclui vídeos recentes e pode atingir vídeos que não foram solicitados pelo bot. Arquivos de áudio e dados internos ocultos do MeTube são preservados. A exclusão é permanente.

As alterações de `/autorizar` e `/revogar` são gravadas em `data/authorized_chats.json` e permanecem após reinicializações. Para editar esse arquivo manualmente, pare o bot antes e inicie-o depois para recarregar as autorizações.

### Exiba os comandos no menu do Telegram

No BotFather, use `/setcommands`, selecione o bot e envie a lista abaixo. Os nomes no menu são escritos sem a barra inicial. A lista do BotFather é independente de `/comandos`.

```text
comandos - Lista os comandos disponíveis
sou_admin - Verifica se este chat é administrador
autorizar - Autoriza um chat (administrador)
revogar - Revoga um chat (administrador)
avisar - Envia um aviso aos chats (administrador)
limpar - Solicita a exclusão dos vídeos
```

## Operação e manutenção

### Limpeza automática

No primeiro dia de cada mês às 03:00 UTC, com o bot em execução, a limpeza automática remove vídeos reconhecidos com idade superior a `CLEANUP_AFTER_DAYS`, calculada pela data de modificação. Arquivos de áudio, como MP3, não são removidos. Se o bot estiver desligado nesse horário, a rotina aguarda o próximo agendamento. Mantenha backups do que for importante.

### Reinicie e atualize

Para reiniciar o bot sem reconstruir a imagem

```bash
sudo docker compose restart telegram-bot
```

Depois de alterar código ou dependências, reconstrua as imagens

```bash
sudo docker compose up -d --build
```

Depois de alterar `.env` ou o Compose, recrie os serviços afetados para aplicar a configuração

```bash
sudo docker compose up -d --force-recreate telegram-bot download-server
```

Para interromper os serviços e consultar os logs

```bash
sudo docker compose stop
sudo docker compose logs --tail=50 telegram-bot download-server
```

Os arquivos de download e `data` são volumes do host e permanecem após parar os contêineres. Ao atualizar o projeto, preserve `.env` e `data/authorized_chats.json`.

## Segurança

- O Funnel é público. Qualquer pessoa com um link válido pode compartilhá-lo ou baixar o arquivo até a expiração. Revogar um chat não invalida links já emitidos.
- A assinatura HMAC vincula o caminho e a expiração ao segredo. O servidor rejeita links inválidos, impede caminhos fora da pasta compartilhada e não oferece listagem de arquivos nem comandos administrativos.
- Se houver suspeita de vazamento, gere um novo `DOWNLOAD_LINK_SECRET`, atualize o `.env` e recrie os dois serviços. Isso invalida os links anteriores.
- A porta HTTP é publicada somente no loopback. Não abra essa porta no roteador nem encaminhe o Funnel para a API do MeTube ou para serviços administrativos.
- Restrinja o acesso ao `.env`, ao JSON de autorizações e aos logs. Links assinados, tokens e IDs podem ser dados sensíveis.
- Use o serviço apenas para baixar conteúdo que você tem autorização para acessar e respeite as condições dos serviços de origem.

## Solução de problemas

| Sintoma | O que conferir |
| --- | --- |
| Erro ao ler JSON ou resposta HTML da API | Confira se `METUBE_URL` aponta para a API real do MeTube. Teste `/history` conforme a instalação. Uma página HTML normalmente indica endereço ou porta incorretos. |
| `ClientConnectorError` | Confira o nome do contêiner, a porta interna, a rede compartilhada e se o MeTube está em execução. |
| MeTube termina sem informar o arquivo | Confira se `METUBE_DOWNLOADS_HOST_PATH` corresponde ao volume real do MeTube e se o bot tem acesso aos arquivos. Verifique os logs do MeTube. |
| Link retorna 404 | Confira se o arquivo ainda existe, se o link expirou, se o segredo mudou e se o Funnel aponta para a porta local correta. Links inválidos retornam 404. |
| Funnel não funciona | Confira o status do Funnel, MagicDNS, HTTPS, `nodeAttrs`, a URL pública e a porta no loopback. Se o Tailscale estiver em contêiner, confira a rede `host`. |
| Bot não responde | Confira `BOT_TOKEN`, o ID do chat no JSON, as permissões e os logs. Chats não autorizados são ignorados. |
| Não consegue salvar autorização ou apagar vídeo | Confira proprietário, grupo e permissões do diretório `data` e da pasta compartilhada. |
| Conversão lenta ou falha | Confira CPU, espaço livre e logs do bot. Evite `mp4` quando não precisar de conversão. |

Não publique logs ou configurações sem remover segredos, links assinados e informações pessoais.

## Estrutura do projeto

| Arquivo | Função |
| --- | --- |
| `bot.py` | Recebe mensagens, controla autorizações, chama o MeTube, acompanha tarefas, prepara MP4 quando solicitado e gera links assinados. |
| `file_server.py` | Serve arquivos por HTTP local após validar assinatura, prazo e caminho. |
| `docker-compose.yml` | Define os serviços `telegram-bot` e `download-server`, redes, portas e volumes. |
| `Dockerfile` e `requirements.txt` | Definem a imagem Python e suas dependências. |
| `.env.example` | Modelo de configuração sem credenciais. |
| `data/authorized_chats.example.json` | Modelo de autorizações para a primeira instalação. |
| `data/authorized_chats.json` | Arquivo local de autorizações, atualizado pelos comandos do bot. Não publique este arquivo. |

### Funções principais do código

| Função | Responsabilidade |
| --- | --- |
| `load_chat_authorizations` e `save_chat_authorizations` | Carregam e gravam a lista local de chats autorizados. |
| `extract_video_request` | Identifica a URL e o sufixo opcional de formato. |
| `queue_and_wait` | Envia a solicitação ao MeTube, acompanha o histórico e responde com o resultado. |
| `find_media_files` | Procura o arquivo final pelo prefixo único quando o histórico aponta para um nome temporário. |
| `convert_video_to_mp4` | Converte com FFmpeg quando `mp4` exige um contêiner MP4 e o arquivo ainda não é MP4. |
| `file_download_url` e `valid_download_token` | Geram e validam a assinatura e o prazo dos links. |
| `monthly_cleanup_loop` e `delete_video_files` | Agendam a limpeza mensal e removem os vídeos selecionados. |

## Publicação no GitHub

Os arquivos `.env` e `data/authorized_chats.json` são locais e estão ignorados pelo Git. O modelo JSON contém valores inválidos para substituição. Não envie downloads, tokens, IDs reais ou links assinados ao repositório.

Antes do primeiro commit, verifique o estado e as regras de exclusão

```bash
git status --short
git check-ignore -v .env data/authorized_chats.json
```

A exclusão do Git não protege arquivos adicionados manualmente pela interface do GitHub. Se um segredo já tiver sido publicado, rotacione-o e remova-o do histórico conforme necessário.

## Referências

- [MeTube](https://github.com/alexta69/metube)
- [Integração com a API do MeTube](https://github.com/alexta69/metube/wiki/Sending-links-to-MeTube)
- [Telegram Bot API](https://core.telegram.org/bots/api)
- [Tailscale Funnel](https://tailscale.com/docs/features/tailscale-funnel)
- [Política de acesso do Tailscale](https://tailscale.com/docs/reference/syntax/policy-file)
- [Docker Compose](https://docs.docker.com/compose/)
