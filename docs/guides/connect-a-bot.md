Make a key for a bot and put it in the config of the bot. Do this when a bot should read or write the store.

## Make a key

1. Open the user menu and select My keys.
2. In the form Make a key, type a name for the key.
3. Select read or write in the field Access.
4. Type the labels of the key, as a comma list, or all.
5. A key with write access must hold a default label. Type it in the field Default label.
6. Type your password and select Make the key.

## Copy the key value

The page shows the value of the new key one time only. Copy it. The store keeps only a hash of the value. It cannot show the value again.

## Put the key in the bot config

After a new key, the page shows an example of the client config. The example holds the URL of the store and the header `X-Kenweave-Key` with the value of the key. The setting `KENWEAVE_MCP_URL` fills the address in the example.

Put the example in the config of your MCP client. The store uses streamable HTTP.

## The Bearer header

The header `Authorization: Bearer` works only with the setting `KENWEAVE_MCP_BEARER=1`. With the setting on, the page shows a second example with `Authorization: Bearer`.

Send the key in one header only. The store refuses two keys.

## Claude Desktop

1. Make a key on the page My keys, as the steps above say. Give the key only the labels that Claude Desktop must hold. Select read in the field Access. A read key is safer for a start.
2. Install Node.js. Claude Desktop starts the small bridge `mcp-remote` with `npx`.
3. Open the file `claude_desktop_config.json` of Claude Desktop.
4. Add one entry to `mcpServers`. The entry runs `npx` with these arguments:
   - `mcp-remote@0.17.4`.
   - The address of the MCP server, for example `https://<your address>/mcp`.
   - `--header` and `X-Kenweave-Key:${KENWEAVE_KEY}`, with no space after the colon.
   - The key goes into `env` of the entry as `KENWEAVE_KEY`. Do not put the key into the arguments.
5. Start Claude Desktop again. Check that the tools of the store show.

The full example of the entry:

```json
{
  "mcpServers": {
    "kenweave": {
      "command": "npx",
      "args": [
        "mcp-remote@0.17.4",
        "https://<your address>/mcp",
        "--header",
        "X-Kenweave-Key:${KENWEAVE_KEY}"
      ],
      "env": {
        "KENWEAVE_KEY": "ps_your-key-here"
      }
    }
  }
}
```

The header `X-Kenweave-Key` comes first. The second form works only with the setting `KENWEAVE_MCP_BEARER=1`, as the section above says. The argument `Authorization:${KENWEAVE_AUTH}` holds no space, because an argument with a space breaks in Claude Desktop. The `env` of the entry holds `KENWEAVE_AUTH` with the value `Bearer ps_your-key-here`.

An address with `http` and not `https` works only for `localhost`, for example through an SSH tunnel. For `http` on a trusted private network, the README of mcp-remote names the option `--allow-http`.

The built-in custom connectors of Claude call the server from the servers of Anthropic, and they work only with a public address.