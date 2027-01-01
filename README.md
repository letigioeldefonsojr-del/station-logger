# Station logger

Saves temperatures for the Batangas Infodesk Graphics Maker, even while the computer is off.

- PAGASA automated stations: Tanauan (Ambulong), Lipa, Taal and Mabini, every 10 minutes
- OpenWeather: all 34 cities and municipalities of Batangas
- Ogimet: reports of the PAGASA Ambulong station

## Set up

1. Settings > Secrets and variables > Actions > **New repository secret**.
   Name: `OPENWEATHER_KEYS`. Secret: your keys, one per line.
2. Actions > **Station logger** > **Run workflow**.
3. After about 15 minutes, look in `data/day`. There is one file for each date.

Never put the keys in a file here. Everyone can read a public repository.

## Use OpenWeather in only one place

The computer and GitHub count their calls separately. On the computer, rename
`openweather_keys.txt` to `openweather_keys_off.txt`.

## Stop

Actions > Station logger > `...` > **Disable workflow**, then cancel the run that is in progress.

## Good to know

- One run lasts 5 hours and 40 minutes, then starts the next one. An hourly check starts it again if it stopped.
- Missed OpenWeather hours are filled in when it starts again within a day. Missed PAGASA readings cannot be recovered.
- `data/calls.json` counts the OpenWeather calls of the day. Leave it there.

Sources: DOST-PAGASA, OpenWeather, Ogimet.
