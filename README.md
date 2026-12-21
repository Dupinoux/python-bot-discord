# Bots Discord

Ce dépôt contient trois bots indépendants. Chaque bot possède son propre
déploiement et ses données persistantes.

## Bot de donjons

```sh
cd bots/donjons
test -f .env || cp .env.example .env
# Renseigner DISCORD_TOKEN et, si souhaité, GUILD_ID dans .env
docker compose up -d --build
```

Les commandes sont `/donjon`, `/donjon-calendrier` et `/donjon-nettoyage`.
Les icônes de classe partagées sont dans `bots/shared/class_icons`. Pour les
retélécharger, lancer `./download_icons.sh` depuis ce dossier. Les événements
sont stockés dans le volume Docker `bot-data`.

## Bot de raids

```sh
cd bots/raid
test -f .env || cp .env.example .env
# Renseigner DISCORD_TOKEN et, si souhaité, GUILD_ID dans .env
docker compose up -d --build
```

La commande `/raid` propose Raid 10, Raid 20 ou Raid 40. Les compositions sont
respectivement 2/2/6, 4/4/12 et 8/8/24 (Tank/Heal/DPS). Le bot inclut aussi
`/raid-calendrier` et la commande administrateur `/raid-nettoyage`. Ses données
sont isolées dans le volume Docker `raid-data`.

## Bot de commandes de métier

```sh
cd bots/commandes-metier
test -f .env || cp .env.example .env
# Renseigner DISCORD_TOKEN dans .env
docker compose up -d --build
```

La base SQLite et le cache des données téléchargées sont stockés dans le volume
Docker `craft-data`.

Les noms de projet Compose sont conservés dans les fichiers `.env` afin que
`docker compose down` cible les mêmes projets et volumes qu'avant le déplacement.

Les fichiers `.env` locaux ne doivent pas être partagés. Le bot de donjons
et le bot de raids utilisent `DISCORD_TOKEN` et `GUILD_ID` depuis leur `.env`.
`GUILD_ID` peut rester vide pour une synchronisation globale des commandes.

## Archive

`archive/bot.py.BACK` conserve l'ancienne copie de `bot.py`; elle n'est pas
utilisée par les configurations Docker.
