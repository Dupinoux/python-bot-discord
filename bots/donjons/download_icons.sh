#!/usr/bin/env bash

set -euo pipefail

SCRIPT_DIR="$(dirname "$0")"
DEST="${SCRIPT_DIR}/../shared/class_icons"
BASE_URL="https://wow.zamimg.com/images/wow/icons/large"

CLASSES=(
    warrior
    paladin
    hunter
    rogue
    priest
    shaman
    mage
    warlock
    druid
)

mkdir -p "$DEST"

echo "Téléchargement des icônes WoW..."
echo

for CLASS in "${CLASSES[@]}"; do
    FILE="classicon_${CLASS}.jpg"
    URL="${BASE_URL}/${FILE}"

    echo -n "Téléchargement de ${CLASS}... "

    if curl -fLsS "$URL" -o "${DEST}/${FILE}"; then
        echo "OK"
    else
        echo "ERREUR"
        rm -f "${DEST}/${FILE}"
    fi
done

echo
echo "Téléchargement terminé."
echo "Images disponibles dans : ${DEST}/"
