# Task 06 — API FastAPI et traces PostgreSQL

L’API accepte une demande Brainstorm, laisse le `RuleRouter` sélectionner le plan, puis exécute le moteur existant en arrière-plan. Le résultat et la trace sont consultables par UUID. PostgreSQL sert aussi de source au WebSocket, y compris après redémarrage de l’application.

## Modules

| Module | Responsabilité |
| --- | --- |
| `backend/api/main.py`, `settings.py` | Configuration, CORS, cycle de vie FastAPI et verrou PostgreSQL par base |
| `backend/api/routes.py`, `schemas.py` | Contrats HTTP et streaming des événements persistés |
| `backend/api/run_manager.py` | Tâches Brainstorm, consommation de l’`EventStream` et arrêt ordonné |
| `backend/api/uploads.py` | Lecture multipart bornée, validation du PDF et stockage privé |
| `backend/database/connection.py`, `models.py` | Moteur asynchrone asyncpg et tables SQLAlchemy |
| `backend/database/repository.py` | Journal, projections, lecture cohérente et reprise des runs interrompus |
| `backend/database/migrations/` | Migration initiale Alembic `0001_task06` |

## Schéma relationnel

```mermaid
erDiagram
    RUNS ||--o{ RUN_EVENTS : journalise
    RUNS ||--o{ RUN_MESSAGES : echange
    RUNS ||--o{ RUN_METRICS : mesure
    RUNS {
        uuid run_id PK
        text plan_id
        text service
        text user_input
        text status
        jsonb final_result
        jsonb error
        jsonb metadata
        timestamptz created_at
        timestamptz updated_at
        timestamptz started_at
        timestamptz completed_at
        int last_sequence
    }
    RUN_EVENTS {
        uuid event_id PK
        uuid run_id FK
        int sequence_number
        text event_type
        jsonb payload
        timestamptz timestamp
    }
    RUN_MESSAGES {
        uuid message_id PK
        uuid run_id FK
        int sequence_number
        text sender
        text recipient
        text message_type
        jsonb payload
        timestamptz timestamp
    }
    RUN_METRICS {
        uuid run_id PK, FK
        text step_id PK
        text agent_id
        int attempts
        jsonb metrics
    }
    UPLOADS {
        uuid upload_id PK
        text original_name
        text storage_key UK
        text mime_type
        int size_bytes
        timestamptz uploaded_at
    }
```

Les séquences d’événements et de messages sont uniques par run. Les trois tables enfants possèdent une clé étrangère avec suppression en cascade. L’index historique couvre `(created_at, run_id)`. Le volume Compose conserve PostgreSQL et le dossier privé contient les PDF sous une clé UUID. Les uploads sont indépendants des runs à ce stade.

Les messages proviennent des événements `message.sent` du Message Bus. Leur horodatage correspond à l’émission de cet événement. Les mesures par étape proviennent des payloads agents et le compteur de tentatives avance à chaque `agent.started`. Les mesures absentes valent `null`. Les identifiants d’agents et d’étapes figurent dans les payloads typés et les métriques. Le champ `duration_ms` du run est calculé lorsque les dates de début et de fin sont disponibles.

`run.metadata` est un objet JSONB réservé aux informations applicatives supplémentaires au niveau du run. La Task 06 l’initialise et le retourne à `{}`. Le POST accepte uniquement `service` et `prompt`. Les informations d’exécution sont accessibles dans les champs du run et les tableaux `messages`, `events` et `metrics`.

## Cycle de vie

1. FastAPI écrit le run `pending`, prépare son `EventStream` et planifie l’exécution. La réponse HTTP `202` contient l’UUID, les chemins relatifs et l’en-tête `Location`.
2. Le moteur Brainstorm route le prompt, exécute le plan, publie les événements et utilise le Message Bus pour faire circuler les résultats intermédiaires. Le service conserve l’UUID du flux fourni par l’API.
3. Le gestionnaire écrit les événements au fur et à mesure. Par événement, une transaction écrit son journal et les modifications correspondantes sur le run, les messages ou les métriques. La base devient visible avant l’envoi au WebSocket. Aucun appel LLM ne s’exécute dans une transaction ouverte par le gestionnaire.
4. L’événement terminal et le statut final sont atomiques. La trace REST combine les tables dans une transaction de lecture `REPEATABLE READ`.

Le moteur conserve ses erreurs structurées et ses délais par tentative. Le gestionnaire journalise un échec générique si une projection ne peut être enregistrée et que PostgreSQL reste accessible. Si PostgreSQL devient inaccessible avant cet enregistrement, le préfixe validé reste en base. Au prochain démarrage, le gestionnaire clôture tout run `pending` ou `running` avec un événement `run.failed` sur la prochaine séquence. Un arrêt ordonné annule les tâches actives et conserve `run.cancelled`.

## API REST

| Méthode | Chemin | Réponse |
| --- | --- | --- |
| GET | `/health` | `200`, disponibilité de l’application |
| POST | `/api/v1/runs` | `202`, `run_id`, `status`, `run_url`, `trace_url`, `events_url` |
| GET | `/api/v1/runs/{run_id}` | `200`, statut, entrée, plan, résultat, erreur, dates et métadonnées |
| GET | `/api/v1/runs` | `200`, `items`, `limit`, `offset`, `next_offset` |
| GET | `/api/v1/runs/{run_id}/trace` | `200`, `run`, `messages`, `events`, `metrics` |
| POST | `/api/v1/uploads` | `201`, `upload_id`, `original_name`, `mime_type`, `size_bytes`, `uploaded_at` |

La création attend `service` et `prompt`. Brainstorm est disponible. Le prompt est nettoyé aux extrémités et doit contenir entre 1 et 12 000 caractères. L’historique est trié par date décroissante puis UUID décroissant. `limit` vaut 20 par défaut, avec un maximum de 100. `offset` vaut 0 par défaut. `status` est un filtre facultatif. Une insertion concurrente peut décaler la pagination par offset.

Le PDF est envoyé dans le champ multipart `file`. L’API vérifie le nom, l’extension, le type MIME, la signature et la taille. Avant toute écriture, elle exige un marqueur de fin complet, puis vérifie en mode strict que le catalogue et l’arbre des pages peuvent être lus et qu’il existe au moins une page. Un fichier réduit à son en-tête, tronqué ou chiffré renvoie `422`. Le reçu expose les métadonnées du fichier et son UUID. L’analyse documentaire relève de la Task 08. [Documentation de PdfReader](https://pypdf.readthedocs.io/en/stable/modules/PdfReader.html)

Les erreurs HTTP ont un champ `detail`. Les paramètres invalides, les UUID invalides et les signatures incorrectes renvoient `422`. Un multipart mal formé renvoie `400`, un run absent `404`, un dépassement de taille `413`, un type de fichier non pris en charge `415`, et un service reconnu indisponible ou un problème de stockage `503`. Les erreurs d’exécution d’un run accepté sont consultables via `error` et `run.failed`.

## WebSocket

`/api/v1/runs/{run_id}/events?after=N` rejoue les séquences strictement supérieures à `N`, puis suit les événements validés en base. Le curseur est un entier décimal non négatif. Pour un run existant, l’API compare le curseur à la dernière séquence enregistrée avant de l’utiliser dans une requête d’événements. Tout dépassement renvoie `4400`, y compris au-delà de la capacité du type `INTEGER` PostgreSQL. Le premier abonnement utilise `after=0`. Le client mémorise la dernière séquence qu’il a traitée pour reprendre après une déconnexion. Le passage du rejeu au direct utilise le même curseur et la même table. La lecture utilise des pages de 100 événements, avec attente de 100 ms lorsque le flux actif rejoint le journal. Chaque socket maintient son propre curseur. Une déconnexion arrête uniquement sa lecture.

Le JSON correspond à `TraceEvent` dans `backend/schemas/events.py`. Utiliser `event_type` comme discriminant. Le WebSocket se ferme avec le code `1000` après le dernier événement terminal, `4404` pour un UUID inexistant, `4400` pour un curseur supérieur au dernier événement validé et `1011` si la livraison échoue. Les entrées invalides et les messages envoyés au flux en lecture seule relèvent du code `1008`. Si le navigateur transmet une origine, elle doit correspondre à `FRONTEND_URL`.

Extrait observé du POST HTTP `202` durant la démonstration.

```json
{
  "run_id": "35715ea5-fd7e-4870-82f9-e160da2826fe",
  "status": "pending",
  "run_url": "/api/v1/runs/35715ea5-fd7e-4870-82f9-e160da2826fe",
  "trace_url": "/api/v1/runs/35715ea5-fd7e-4870-82f9-e160da2826fe/trace",
  "events_url": "/api/v1/runs/35715ea5-fd7e-4870-82f9-e160da2826fe/events"
}
```

Événement observé pendant que le run avait le statut `running`.

```json
{
  "event_id": "ec3e8d9e-6832-4773-bf32-05457b3c0770",
  "run_id": "35715ea5-fd7e-4870-82f9-e160da2826fe",
  "sequence_number": 4,
  "timestamp": "2026-12-23T01:50:59.692318Z",
  "event_type": "agent.started",
  "payload": {"agent_id": "brainstorm.generator", "step_id": "generate"}
}
```

Après réception de `run.completed`, les appels GET ont retourné une synthèse structurée, 12 événements, 2 messages et 3 lignes de métriques pour ce run. Les deux réponses GET étaient identiques après redémarrage complet d’Uvicorn, avec PostgreSQL 15.20 conservé.

## Installation et démarrage sous PowerShell

À la racine du dépôt, copier l’exemple seulement si aucun `.env` n’existe.

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
python -m venv .venv
$py = '.\.venv\Scripts\python.exe'
& $py -m pip install -r backend/requirements.txt
docker compose up -d --wait postgres
& $py -m alembic upgrade head
& $py -m alembic current
& $py -m uvicorn backend.api.main:app --host 127.0.0.1 --port 8000
```

| Variable | Rôle |
| --- | --- |
| `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` | Initialisation du volume par PostgreSQL |
| `POSTGRES_PORT` | Port hôte publié sur 127.0.0.1, par défaut 55432 |
| `DATABASE_URL` | URL PostgreSQL de l’API et d’Alembic, avec le même port que Compose |
| `FRONTEND_URL` | Origine CORS et WebSocket, par défaut `http://localhost:5173` |
| `MASE_UPLOAD_DIR` | Dossier privé de l’API, par défaut `uploads` |
| `MASE_MAX_UPLOAD_BYTES` | Limite du contenu du fichier, par défaut 10 Mio |
| `LLM_PROVIDER` | Adaptateur existant, `mock` dans l’exemple |
| `MASE_TEST_DATABASE_URL` | Base dédiée aux tests d’intégration, avec nom se terminant en `_test` |

Les interfaces sont disponibles dans [Swagger UI](http://localhost:8000/docs) et [ReDoc](http://localhost:8000/redoc).

```powershell
$api = 'http://127.0.0.1:8000'
Invoke-RestMethod "$api/health"
$body = @{service='brainstorm'; prompt='Suggest ideas for a campus mobility pilot.'} | ConvertTo-Json
$run = Invoke-RestMethod "$api/api/v1/runs" -Method Post -ContentType 'application/json' -Body $body
Invoke-RestMethod "$api$($run.run_url)"
Invoke-RestMethod "$api$($run.trace_url)"
Invoke-RestMethod "$api/api/v1/runs?limit=5&status=completed"
# Avec un PDF local
curl.exe -F 'file=@document.pdf;type=application/pdf' "$api/api/v1/uploads"
```

## Validation sur un PostgreSQL isolé

Les commandes suivantes utilisent le profil d’exemple pour démarrer un projet Compose et un volume de test dédiés. Choisir un port libre et adapter le remplacement si la configuration d’exemple a changé.

```powershell
$py = '.\.venv\Scripts\python.exe'
$env:POSTGRES_PORT = '55436'
$env:POSTGRES_DB = 'mase_task06_test'
$sampleUrl = (Select-String -LiteralPath .env.example -Pattern '^DATABASE_URL=').Line.Split('=',2)[1]
$env:DATABASE_URL = $sampleUrl.Replace(':55432/mase_v2', ':55436/mase_task06_test')
$env:MASE_TEST_DATABASE_URL = $env:DATABASE_URL
$env:LLM_PROVIDER = 'mock'
docker compose --env-file .env.example -p mase-task06-verification up -d --wait postgres
& $py -m alembic upgrade head
& $py -m alembic current
& $py -m alembic check
& $py -m pytest -v tests
& $py -m scripts.demo_task06 --port 58006
```

Le script lance deux processus Uvicorn successifs, vérifie HTTP et WebSocket, compare les JSON avant et après redémarrage, puis valide deux runs concurrents. Il retient les réponses du `MockLLMAdapter` jusqu’à réception de `agent.started` pour vérifier le direct. Les preuves se trouvent dans `_task06_delivery/evidence/e2e.json` et les deux journaux Uvicorn. Le cycle `downgrade base` puis `upgrade head` est réservé à une base vide jetable. Il supprime les tables de données.

## Limites et intégration Task 07

L’exécution Brainstorm utilise un seul processus API par base, avec un verrou PostgreSQL au démarrage. Les runs actifs restent en mémoire du processus et sont clôturés en échec au redémarrage après interruption. Les clients peuvent continuer à rejouer la partie sauvegardée. Le montage développeur utilise une origine locale autorisée.

`MockLLMAdapter` renvoie des réponses déterministes hors ligne aux agents Brainstorm. Ses compteurs de tokens sont estimés à partir de la longueur des chaînes et sa latence est configurée. La démonstration vérifie le routage, l’orchestration, le streaming, la synthèse structurée et la persistance. La qualité des réponses, les performances, le comptage de tokens et la facturation d’un fournisseur réel restent hors de cette validation.

Pour la Task 07, créer les runs par POST, construire l’URL WebSocket à partir de `events_url` et appliquer les événements par `sequence_number`. Recharger le détail à réception d’un événement terminal et utiliser `trace_url` pour le replay. L’historique fournit les chemins à construire à partir du `run_id`. Les uploads renvoient un UUID indépendant à conserver côté client jusqu’à l’intégration documentaire.
