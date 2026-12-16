# Sources to Add

Public sources that would fit here but have no recipe yet, because each needs an API key. The keys are free.
To add one, get a key, then follow [Writing Recipes](/guide/writing-recipes#an-api-that-needs-a-key).

| Source | What it has | Get a key | How the key is sent | API docs |
|---|---|---|---|---|
| U.S. Energy Information Administration (EIA) | Oil and gas spot prices (WTI, Brent, Henry Hub), weekly oil and gas storage, refinery use, U.S. electricity | [Register](https://www.eia.gov/opendata/register.php) | query parameter `api_key` | [API v2](https://www.eia.gov/opendata/documentation.php) |
| GIE AGSI | Gas storage levels in Europe, by country, company and facility | [Account](https://agsi.gie.eu/account) | header `x-key` | [PDF](https://www.gie.eu/transparency-platform/GIE_API_documentation_v007.pdf) |
| GIE ALSI | LNG terminals in Europe: inventory and send-out | [Account](https://alsi.gie.eu/account) (one key can cover AGSI and ALSI) | header `x-key` | [PDF](https://www.gie.eu/transparency-platform/GIE_API_documentation_v007.pdf) |
| NASA FIRMS | Active fires and other heat sources seen by satellite (VIIRS, MODIS) | [Map key](https://firms.modaps.eosdis.nasa.gov/api/map_key/) | in the URL path | [Area API](https://firms.modaps.eosdis.nasa.gov/api/area/) |
| Cloudflare Radar | Internet outages and traffic by country | [API token](https://developers.cloudflare.com/radar/get-started/first-request/) | bearer token | [Radar API](https://developers.cloudflare.com/api/resources/radar/) |

NASA FIRMS also needs work on the compiler first: it answers CSV, and API recipes read JSON and can't take a
credential in the URL path.
