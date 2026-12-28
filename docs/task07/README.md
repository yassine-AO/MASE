# Task 07 — Vérification de l’interface MASE

Validation locale du 28 décembre 2026 sur la branche `feature/task-07-frontend`, à partir de `main` au commit `6de54ca`. La revue par un coéquipier reste à effectuer.

## Résultats

| Contrôle | Résultat | Preuve |
| --- | --- | --- |
| Installation avec le verrouillage npm | `npm ci` réussi dans une copie temporaire | [Dépendances](../../frontend/package-lock.json) |
| TypeScript et production | Application, tests et configuration Playwright vérifiés, compilation Vite réussie | [Sortie de compilation](build.txt) |
| Backend | 234 tests réussis avec PostgreSQL, aucun ignoré | [Sortie Pytest](backend.txt) |
| Navigateur | 19 scénarios simulés et 1 parcours intégré | [Sortie Playwright](playwright.txt) |

Les vérifications ont utilisé Python 3.11.18, PostgreSQL 15.20, Node.js 22.23.4, npm 10.9.9, Playwright 1.66.1 et Chrome local. Starlette signale une dépréciation de l’utilisation de `httpx` dans son client de test. Les sorties jointes sont des extraits des commandes locales, sans chemins personnels.

## Parcours intégré

Le [test navigateur](../../frontend/tests/workspace.spec.ts) génère un PDF, vérifie son reçu, lance une demande Brainstorm, puis compare les identifiants et les numéros de séquence reçus en direct à la trace relue depuis l’historique. Il vérifie la synthèse après rechargement et utilise les commandes de rejeu.

La simulation `d9aeee3d-4ff8-4d30-9a16-6658c3cf7667` a terminé le plan `brainstorm.standard.v1`. Les 12 événements du flux correspondent aux 12 événements persistés, dans le même ordre. Une relecture REST indépendante a confirmé les séquences 1 à 12, les deux messages et les trois entrées de métriques. Cet identifiant appartient à la base locale de validation. Une nouvelle exécution crée un autre identifiant.

Les échanges HTTP et WebSocket ainsi que la persistance PostgreSQL sont réels. Le fournisseur de modèle est simulé avec `LLM_PROVIDER=mock`. Ces tests ne mesurent ni la pertinence d’un modèle externe, ni son coût, ni son temps de réponse.

## Captures

| Vue | Ordinateur | Mobile | Données |
| --- | --- | --- | --- |
| Atelier | [Saisie](workspace.png) | [Saisie](atelier-375.png) | API locale sur ordinateur, simulation sur mobile |
| Suivi | [Tentative et progression](live.png) | — | Flux simulé avec interruption |
| Synthèse | [Simulation rouverte](run.png) | [Idées et références](results-mobile.png) | API locale sur ordinateur, simulation sur mobile |
| Historique | [Cinq statuts](history-1280.png) | [Liste compacte](history-375.png) | Réponses simulées |
| Rejeu | [Message entre agents](replay-1280.png) | [Commandes et message](replay-375.png) | Trace simulée |

Les vues mobiles utilisent une largeur de 375 pixels dans Chrome. Elles ne constituent pas un test sur téléphone physique.

## Reproduire les vérifications

Suivre le [guide de démarrage](../../README.md#j-local-development-setup). Utiliser une base de développement pour FastAPI. Pour Pytest, réserver une autre base jetable dont le nom se termine par `_test`. Avec les paramètres Docker Compose par défaut, créer cette base une seule fois depuis la racine du dépôt.

```bash
docker compose exec -T postgres createdb -U mase mase07_test
```

Dans l’environnement Python activé, depuis la racine, exécuter les tests avec cette base dédiée. Adapter le port si nécessaire. La validation locale a utilisé le port 55437 au lieu du port par défaut 55432.

```bash
MASE_TEST_DATABASE_URL=postgresql+asyncpg://mase:mase_local@127.0.0.1:55432/mase07_test python -m pytest -q tests
```

Avec FastAPI prêt sur le port 8000, le modèle simulé actif, Chrome installé et Vite déjà lancé sur le port 5173, exécuter les commandes suivantes dans `frontend/`.

```bash
npm run build
MASE_REUSE_VITE=1 MASE_E2E=1 CHROME_CHANNEL=chrome npm test -- --workers=2 --reporter=list
```

Sans serveur Vite déjà actif, retirer `MASE_REUSE_VITE=1`. Pour utiliser Chromium fourni par Playwright, exécuter `npx playwright install chromium` et retirer `CHROME_CHANNEL=chrome`. Les captures sont régénérées dans `frontend/test-results/`.

## Vérifications pour la revue

- [ ] Importer un PDF et retrouver son reçu dans le même onglet après actualisation. Vérifier que le PDF reste indépendant de la simulation. L’analyse documentaire relève de la Task 08.
- [ ] Envoyer un exemple et vérifier le plan, les agents, les recommandations et leurs références internes. Brainstorm ne fournit pas de citations externes.
- [ ] Filtrer l’historique, ouvrir le même identifiant et retrouver la synthèse après actualisation.
- [ ] Mettre le rejeu en pause, inspecter un message, changer de vitesse et revenir à la dernière étape. Le rejeu est local et ne crée aucune nouvelle simulation.
- [ ] Vérifier les erreurs de fichier, les états vides et la navigation sur écran étroit.
