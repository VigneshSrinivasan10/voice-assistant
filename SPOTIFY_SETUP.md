# Link Spotify to the voice assistant

1. Open your app in the Spotify Developer Dashboard. Copy its client ID and secret to `SPOTIFY_CLIENT_ID` and `SPOTIFY_CLIENT_SECRET` in this repo’s private `.env`. [Spotify Developer Dashboard](https://developer.spotify.com/dashboard)
2. Register the exact address in `SPOTIFY_REDIRECT_URI` under the app’s redirect URIs. Use an explicit loopback IP, for example `http://127.0.0.1:7860/callback`. If your existing app already uses `http://127.0.0.1:8888/callback`, keep that value. The assistant serves the callback itself and defaults to its port. [Redirect URI requirements](https://developer.spotify.com/documentation/web-api/concepts/redirect_uri)
3. Run `./start-assistant.sh`. Open the printed address, select **Connect Spotify**, and grant access on Spotify’s page. The assistant exchanges the authorization code and caches the token on the server. The browser returns to the assistant after sign-in.
4. Open Spotify on your preferred player. In the assistant, select **Enable “Hey Yoda”** and say “Hey Yoda, play Teardrop by Massive Attack.” Spotify plays through the selected Spotify Connect device. The assistant’s voice plays through your browser. [Spotify playback requirements](https://developer.spotify.com/documentation/web-api/reference/start-a-users-playback)

Say “What’s the volume on Drummerbot?” or “Set Drummerbot to 15% volume” to target that Spotify Connect player by name. “Turn the music down by two points” targets the active player. Players with fixed volume use their own volume controls. [Spotify volume controls](https://developer.spotify.com/documentation/web-api/reference/set-volume-for-users-playback)

Playback control requires Spotify Premium. If Spotify denies access in development mode, check the app’s authorized users. If you have several idle players, select the one you want in Spotify. Use **Reconnect Spotify** to renew account access.
