# Licence de Eau 22

Copyright © 2026 p-philippe (compte GitHub) et contributeurs.

Sous licence EUPL

Le code, les pages et la documentation de Eau 22 sont publiés sous la **Licence
publique de l'Union européenne, version 1.2 ou ultérieure** (EUPL-1.2-or-later). Le texte
officiel, en français, est dans le fichier [LICENSE](LICENSE). Lui seul fait foi.

## En clair

- **Vous pouvez** utiliser Eau 22, le copier, le modifier et le redistribuer, pour
  tout usage, y compris professionnel, gratuitement.
- **Vous devez** garder les mentions de licence et d'auteur, signaler vos modifications et
  leur date, et publier votre version modifiée sous la même licence (ou une licence
  compatible, par exemple la GPL v3), code source compris, si vous la diffusez ou la mettez
  en ligne.
- **Sans garantie** : c'est un démonstrateur. Pour les restrictions d'eau, seul l'arrêté du préfet fait foi :
  [vigieau.gouv.fr](https://vigieau.gouv.fr).

## Ce qui garde sa propre licence

Les données restent sous la licence de leurs producteurs. Licence ouverte 2.0 : réutilisation libre, en citant la source et
la date. Licences relevées le 24 décembre 2026.

| Données | Producteur | Licence |
|---|---|---|
| Pluie, évaporation et humidité du sol (SIM2) | Météo-France | Licence ouverte 2.0 |
| Pluie des stations (données climatologiques de base), quand SIM2 est en retard | Météo-France | Licence ouverte 2.0 |
| Pluie prévue (Open-Meteo, mode automatique) | Open-Meteo, d'après Météo-France et d'autres services météo | CC BY 4.0 |
| Pluie prévue de secours (ARPEGE 0,1°) | Météo-France | Licence ouverte 2.0 |
| Restrictions d'eau (VigiEau) | Ministère de la Transition écologique | Licence ouverte 2.0 |
| Cours d'eau (BD Topage) | Système d'information sur l'eau (Sandre, IGN, OFB) | Licence ouverte 2.0 |
| Rivières, nappes, ruisseaux (Hub'Eau : hydrométrie, piézométrie, ONDE) | Système d'information sur l'eau (BRGM, OFB, services de l'État) | Licence non précisée sur la fiche de l'API ; data.gouv.fr applique par défaut la Licence ouverte 2.0 |
| Seuils de sécheresse des rivières | DREAL Bretagne, hydrologie-bretagne.fr | Pas de licence affichée sur ce site ; les débits que la DREAL publie sur data.gouv.fr sont en Licence ouverte 2.0 |
| Contours des communes (geo.api.gouv.fr) et des départements (Admin Express) | IGN, Etalab | Licence ouverte 2.0 |

`donnees/eau22.sqlite` et les données inscrites dans `site/index.html` sont calculées à partir de ces bases : mêmes conditions,
en citant aussi « Eau 22 ».

Le calcul utilise des bibliothèques installées à part, chacune sous sa licence : numpy, pandas, eccodes ; `@vercel/blob` pour les avis.
