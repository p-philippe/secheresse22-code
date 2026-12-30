# Eau 22

Carte de l'eau des Côtes-d'Armor : <https://eau22.vercel.app>

| Indicateur | Base ouverte | Pas de temps |
|---|---|---|
| Pluie tombée, pluie sur 12 mois, humidité du sol | Météo-France SIM2 (data.gouv.fr) | jour |
| Pluie prévue à 4 jours, par tranches de 3 h | Météo-France (AROME, ARPEGE), via Open-Meteo, puis modèles plus larges au-delà de 4 jours environ, lu par le connecteur Crues 22 ; en secours : Météo-France ARPEGE (data.gouv.fr) | 1 h |
| Rivières, débit en direct | Hub'Eau, lu par le connecteur Crues 22 ; le navigateur interroge Hub'Eau si la lecture manque | à l'ouverture d'une fiche |
| Rivières (jour, 30 jours, 12 mois) | Hub'Eau hydrométrie, stations et seuils de sécheresse de la DREAL Bretagne (hydrologie-bretagne.fr) | jour |
| Nappes (30 jours, 12 mois ; dernière mesure dans la fiche) | Hub'Eau piézométrie | jour |
| Ruisseaux | Hub'Eau ONDE | campagne |
| Nappes dans 3 mois : basse, incertaine ou normale, si la pluie est faible, normale ou forte | Hub'Eau piézométrie, Météo-France SIM2 | jour |
| Pluie minimale pour que chaque nappe soit normale dans 3 mois (mm et % de la normale) | Hub'Eau piézométrie, Météo-France SIM2 | jour |
| Restrictions : eau du robinet, de rivière, de nappe | VigiEau (data.gouv.fr) | jour |
| Communes, départements, cours d'eau | geo.api.gouv.fr, IGN Admin Express, BD Topage | |

## Calcul

Très bas : moins de 10 % des années passées. Bas : moins de 30 %. Haut : plus de 70 %. Très haut : plus de 90 %.

```
pip install -r requirements.txt
python pipeline/construire.py --maj     # données du jour
python -m unittest discover tests
```

Nappes : la série journalière de Hub'Eau peut avoir plus d'une semaine de retard. Les derniers jours viennent de ses mesures
en direct : le plus haut niveau de chaque jour fini, égal à la valeur journalière sur 31 ou 32 jours communs pour les 12 nappes
(à 5 mm près, 30 décembre 2026). Sans concordance, ou sans réponse, la série journalière reste seule.

Toutes les mesures (débits, nappes, pluie et sols SIM2, pluie prévue, pluie des stations, ruisseaux, seuils de sécheresse,
restrictions) sont lues par le connecteur Crues 22. S'il ne répond pas, si sa lecture a plus de 26 heures, ou si ses restrictions
ne sont pas celles du jour, le programme lit la source lui-même ; `lectures_directes` dans `site/etat.json` le dit.
Fond de carte (communes et population, départements voisins, cours d'eau) et grille SIM2 : lus à leur source une fois par mois.

Nappes dans 3 mois (`pipeline/nappes.py`) : un bilan d'eau par nappe (sol, recharge, vidange), qui part du dernier niveau
mesuré. Pluie normale : médiane des mêmes 3 mois depuis 1991 ; faible : −25 % ; forte : +25 %. Poids de chacune :
part des années depuis 1991 où la pluie en a été la plus proche (table `pluies_3_mois`). Risque total : les trois risques pondérés
par ces poids ; vérifié sur 1 565 départs passés (nappe basse dans 41 % des cas quand il annonçait autour de 40 %).
Chaque mise à jour refait les essais sur les années passées (table `nappes_essais`). Pluie des trois derniers mois, donnée en repère : 90 jours réels, face à la médiane des mêmes jours depuis 1991. Pluie minimale (table `nappes_pluie_minimale`) : plus petite quantité qui rend la nappe
normale. Basse ou normale : au moins 2 chances sur 3 ; incertaine entre les deux. Les nombres affichés sont ceux des points de la carte.

Base produite : `donnees/eau22.sqlite`. Résumé du jour pour le connecteur Crues 22 : `site/etat.json` (`pipeline/etat.py`).

Mise à jour : `.github/workflows/maj.yml` (branche `main`), deux fois par matin, à l'heure de Paris en hiver (une heure de plus en été) :

- 6 h 12 : pluie prévue du jour et restrictions du jour. VigiEau est complet vers 6 h 05.
  La page ouverte relit ensuite la pluie prévue chaque heure auprès du connecteur : mêmes chiffres que Crues 22 et Ruissellement22.
- 9 h 04 : tout le reste, jusqu'à la veille. Météo-France publie la pluie et le sol de la veille à 9 h 03 (68 parutions sur 73,
  du 5 octobre au 23 décembre 2026, d'après l'historique de data.gouv.fr) ; le programme l'attend 10 minutes au plus.
  Les rivières n'attendent pas la pluie : elles ont leur propre dernier jour (`date_rivieres`).

Ces départs sont lancés de l'extérieur, car la programmation de GitHub part avec 7 à 9 heures de retard : elle reste en secours.
Si une base ne répond pas, le site garde ses données précédentes.

SIM2 en retard (`pipeline/relais.py`) : la pluie des stations de Météo-France (données climatologiques de base, par jour et par
heure) prolonge le dernier fichier, sept jours au plus, et l'humidité du sol est calculée avec cette pluie. La page dit que ces jours
sont provisoires (`sim2` : dernier jour du vrai fichier). Dès que SIM2 reparaît, il les remplace. Essais : en tête du fichier.

Site : dossier `site/`, hébergé sur Vercel. Chaque envoi sur `main` le met en ligne. `site/index.html` est produit par la commande ci-dessus.
Avis : `site/api/avis.js`, anonymes, gardés 12 mois dans un espace privé. Pour les relire, ouvrir
`/api/avis` à l'adresse technique du déploiement (connexion Vercel demandée).

## Aperçus Vercel

Pour ménager les 10 Go de l'offre gratuite, Vercel ne construit que `main` (`ignoreCommand` de `site/vercel.json`). Pour obtenir l'adresse d'essai
d'une branche, écrire `[apercu]` dans le message de son dernier commit.

## Licence

Code sous Licence publique de l'Union européenne, version 1.2 ou ultérieure (EUPL-1.2-or-later) : [LICENSE](LICENSE).
Explications, sources et licences des données : [AVIS_DE_LICENCE.md](AVIS_DE_LICENCE.md).

### Usage commercial autorisé

L'EUPL permet à une entreprise de reprendre ce code, de le modifier et de vendre une offre, sans
demander d'accord ni payer. Si elle le diffuse ou le propose en ligne, elle doit notamment :

- garder les mentions d'auteur et de licence, et joindre la licence ;
- signaler ses modifications et leur date ;
- donner accès au code source de sa version, sous la même licence ou une licence compatible.

Ce droit porte sur le code. Les données gardent la licence de leurs producteurs, détaillée dans l'avis de licence.

Ce résumé n'ajoute aucune condition : seul le texte de [LICENSE](LICENSE) fait foi. Sources et licences
des données : [AVIS_DE_LICENCE.md](AVIS_DE_LICENCE.md).
