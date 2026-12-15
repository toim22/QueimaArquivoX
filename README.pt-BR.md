<div align="center">

<img src="icone.svg" alt="Ícone do Queima de Arquivo X" width="180">

# Queima de Arquivo X

**Apaga devagar seus posts, respostas, reposts, curtidas e itens salvos do X, num painel que roda só no seu computador.**

![Windows](https://img.shields.io/badge/Windows-10%20%7C%2011%20%28x64%29-555?labelColor=3a3a3a)
![Mac](https://img.shields.io/badge/Mac-n%C3%A3o%20testado-555?labelColor=3a3a3a)
![idiomas](https://img.shields.io/badge/idiomas-portugu%C3%AAs%20%7C%20ingl%C3%AAs-2ea043?labelColor=3a3a3a)
![feito com](https://img.shields.io/badge/feito%20com-Python%20%2B%20Playwright-FF6A3D?labelColor=3a3a3a)

[English](README.md) · **Português**

</div>

Usa o seu próprio navegador logado no X. Também ajuda a limpar quem você segue.
Ele remove **um item a cada 10 a 30 segundos** (aleatório), faz pausas longas,
respeita um limite por dia, salva o progresso e espera sozinho se o X começar a
dar erro.

Roda só no seu computador e nunca vê a sua senha: você mesmo entra no X numa
janela normal do Chrome.

## 1. Instalar (uma vez)

**Windows:** dê dois cliques em `instalar.bat`.

Ele baixa e instala tudo **dentro desta pasta**, em `runtime/`, sem instalar
nada no Windows:
- Python 3.15.1 "embeddable" (o oficial do python.org)
- Playwright e as dependências dele (`requirements-win.txt`)
- Chromium, só se o Google Chrome não estiver instalado

Cada download é conferido pelo checksum SHA-256 antes de ser usado. Para
desinstalar, apague a pasta `runtime/`. Para reinstalar, rode o `instalar.bat` de novo.

**Mac:** no Terminal, nesta pasta: `bash setup-mac.sh` (precisa do `python3`;
cria `runtime/venv`). Não testado.

## 2. Usar

Dê dois cliques em `abrir-painel.bat`. O painel abre no navegador e tem tudo:
entrar no X, simular, queimar, seguidores, várias contas.

Pela linha de comando (Windows), use o Python da pasta:
```
runtime\python\python.exe x_cleaner.py login
runtime\python\python.exe x_cleaner.py run --dry-run
runtime\python\python.exe x_cleaner.py run
```
`run-windows.bat` e `unfollow-windows.bat` fazem o mesmo com dois cliques.

**Entrar no X:** abre uma janela normal do Chrome (sem automação, então passkey,
código 2FA e chave de segurança funcionam). Entre, espere a timeline aparecer e
**feche aquela janela**.

**Simule antes:** `--dry-run` (ou "Simular" no painel) lista o que **seria**
apagado sem tocar em nada.

Pode parar a qualquer hora; ao rodar de novo, ele continua de onde parou.
Deixe o computador acordado enquanto roda.

## Seus dados ficam em `dados/`

Tudo que é seu fica na pasta `dados/`, que o git ignora inteira (veja o
`.gitignore`): o login salvo do Chrome (`browser-profile/`, `browser-profiles/`),
as configurações (`config.json`), o progresso (`progress.json`), o log
(`x-cleaner.log`), as contas (`accounts.json`), as listas de seguidores e o
arquivo do X importado. Nada disso vai para o GitHub. Versões antigas guardavam
esses arquivos ao lado do código; o programa move tudo para `dados/` sozinho.

## Painel (interface)

Dê dois cliques em `abrir-painel.bat`. Abre uma
página no navegador, só no seu computador, onde você liga/desliga o que apagar,
ajusta filtros e ritmo, roda (simulação ou para valer), para, faz login e
acompanha o log. Ela salva no mesmo `config.json`. Deixe a janela preta aberta
enquanto usa; fechar ela encerra o painel e para o que estiver rodando.

**Números por conta:** os contadores do painel (e o limite por dia) contam só a
conta que está no campo "Conta (@)". O `progress.json` guarda todas as contas
juntas, mas cada item fica marcado com a conta de onde saiu.

**Só com palavras:** no topo de "O que apagar", troque "Tudo" por "Só com
palavras" e digite as palavras (Enter depois de cada uma). Ele apaga só os itens
marcados (posts, respostas…) cujo texto contenha qualquer uma delas, ignorando
maiúsculas e acentos. No config.json isso é `keyword_mode` + `only_keywords`.

**Seguidores:** o card "Seguidores" deixa de seguir todos, só quem não é
verificado, ou só quem não te segue de volta (cada um com "Simular" antes). A
opção "Mostrar quem não me segue de volta" só lê a lista de quem você segue e
mostra no painel quem não te segue; não muda nada. A lista fica em `nao-seguem.json`.
Pela linha de comando: `x_cleaner.py unfollow --who all|unverified|nonfollowers`
e `x_cleaner.py nonfollowers`.

**Mais no card Seguidores:** "Deixar de seguir contas fantasmas" deixa de seguir
contas com cara de robô ou abandonadas (sem foto, ou sem bio e com o @ cheio de
números). Elas não são removidas dos seus seguidores. "Ver quem deixou de me
seguir" lê seus seguidores, guarda em `seguidores.json` e, da segunda vez em
diante, mostra quem saiu desde a última leitura. Se o X carregar só parte da
lista, essa leitura é descartada para não acusar ninguém por engano.
Linha de comando: `unfollow --who ghosts` e `followers`.

**Só verificados:** as duas listas (quem não te segue de volta e quem deixou de te
seguir) têm o botão "Só verificados", que mostra só as contas com selo. "Copiar @s"
copia o que estiver aparecendo.

**Várias contas:** a setinha ao lado do seu perfil, no topo, troca de conta e
tem "Adicionar conta". Cada conta tem o próprio login salvo (as novas ficam em
`browser-profiles/`; a primeira continua em `browser-profile/`), então dá para
trocar sem sair e entrar de novo. A lista fica em `accounts.json`.

**Outros:** "Itens salvos" em "O que apagar" limpa seus favoritos do X.
"Só os que flopparam" apaga só posts e respostas com menos de N curtidas (é o
mesmo ajuste `keep_if_likes_at_least`). Com o arquivo do X carregado, o modo
"Só com palavras" mostra quantos tweets têm cada palavra. Enquanto roda, a barra
de baixo mostra o progresso e o tempo que falta, e o Windows avisa quando terminar
(se você permitir as notificações do navegador).

**Idioma:** o botão PT | EN no topo troca o painel entre português e inglês. Na primeira vez ele segue o idioma do navegador; a escolha fica em `config.json` (`lang`).

**Entrar e Sair:** os dois ficam na barra de cima. "Sair" encerra a sessão no
próprio X, apaga a pasta do Chrome daquela conta em `dados/` (cookies e tudo que
a mantém conectada) e tira a conta da lista. Se a página do X falhar ou a janela
for fechada, o login deste computador é apagado do mesmo jeito. Seu Chrome normal
não muda, e o progresso fica guardado. Se a sessão já tiver caído, o botão vira
"Remover conta". Linha de comando: `x_cleaner.py logout`.

## Apagar a partir do arquivo do X

O perfil do X só mostra parte do histórico. Para alcançar todos os tweets:
1. No X: Configurações → Sua conta → Baixar um arquivo dos seus dados. Espere o aviso.
2. No painel, em "De onde apagar", escolha **Arquivo do X** e carregue o `.zip`
   (ou `x_cleaner.py import-archive caminho.zip`). Só a lista de tweets é lida
   e guardada em `archive-tweets.json`.
3. Os mesmos filtros valem (tipos, palavras, idade, proteções). Cada tweet é aberto
   pelo link direto e apagado; os que já não existem são marcados como resolvidos.

## Settings (`dados/config.json`)

Created on first run. The panel edits it; you can also edit it with any text editor, then restart.

| Setting | Default | Meaning |
|---|---|---|
| `lang` | `""` | Idioma do painel: `"pt"` ou `"en"`. Vazio = segue o navegador. |
| `older_than_days` | 180 | Only delete items older than this. `0` = everything. Also `--older-than-days 365` on the command line. |
| `only_between_on` / `only_between` | false / `["", ""]` | Only delete items posted between two dates (`"2024-01-01"`). An empty side has no limit. Not used for likes. |
| `keep_between_on` / `keep_between` | false / `["", ""]` | Never delete items posted between two dates. |
| `remove_bookmarks` | false | Also clear your bookmarks (Itens salvos). |
| `delete_posts` / `delete_replies` | true | What to delete. |
| `undo_reposts` | false | Also remove your reposts (retweets). |
| `remove_likes` | false | Also unlike posts on your Likes tab (any age; X doesn't show when you liked something). |
| `keep_pinned` | true | Never delete your pinned post. |
| `keep_if_likes_at_least` | 0 | e.g. `50` keeps any post with 50+ likes. |
| `keep_ids` | [] | Post IDs to never delete (the number at the end of a post's URL). |
| `keep_keywords` | [] | Skip posts containing any of these words, e.g. `["#work", "wedding"]`. |
| `min_delay_seconds` / `max_delay_seconds` | 15 / 30 | Random wait between deletions. |
| `long_break_every` / `long_break_minutes` | [40,60] / [5,15] | Longer random breaks. |
| `daily_cap` | 400 | Max deletions per day. `0` = no cap. |
| `on_daily_cap` | "wait" | `"wait"` sleeps until tomorrow and continues; `"stop"` exits. |
| `use_search` | true | Uses X search (`from:you until:date`) to jump straight to old posts. |

At 15 to 30 seconds per item plus breaks, expect roughly 120 to 150 deletions
an hour, and up to `daily_cap` a day.

## How it finds your posts

1. **Search pass:** searches `from:yourhandle until:<cutoff date>`, newest first,
   and works backwards in time. This skips your recent posts entirely.
2. **Profile pass:** scrolls each profile tab that matches your settings:
   *Posts* (`/handle`), *Replies* (`/handle/with_replies`) and *Reposts* (`/handle/reposts`).
3. **Likes pass** (only if `remove_likes` is on).

Scrolling has limits: X sometimes stops loading after a few thousand items.
If a run finishes but old posts remain, just run it again later; it picks up
anything new it can reach.

## If something goes wrong

- **"You're logged out"**: click "Entrar no X" in the panel.
- **It keeps backing off**: X is throttling you. It waits 5, 10, 20... up to 120
  minutes automatically. If it happens often, raise the delays or lower `daily_cap`.
- **Nothing gets deleted and it says "no-delete-option"**: your X language may use a
  different word for "Delete". Add it to `delete_words` in `dados/config.json`.
- **Start over**: delete `dados/progress.json` (nothing on X is affected).
- **Log out the tool**: "Sair" in the panel, or delete `dados/browser-profile`.

## A word on risk

Deletions are permanent. Run `--dry-run` first. Automating the X website is
against X's terms in the strict sense; the slow pacing makes it look like a
person, but there's always a small chance of a temporary lock. If you want a
backup, request your archive first (Settings > Your account > Download an
archive of your data).
