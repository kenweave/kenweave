# Install the people-requester plugin

The write tools of a people store hold two inputs, `requester` and `requester_proof`. The model does not set them. A plugin of the Hermes gateway sets them from the session, after the model wrote the tool call, and signs them with the private key of the bot. The store verifies the signature, so the audit knows that the gateway, and not a model, set the requester.

This guide uses invented names: the bot `scout`, the agent key `scout`, the people server under the prefix `mcp__home__people_work_`, and the bot host `bot-box`.

## 1. Copy the plugin

Copy `integrations/hermes/people-requester/` of a release tag of the store into the plugin folder of the bot:

```
cp -r people-store/integrations/hermes/people-requester ~/.hermes/plugins/people-requester
```

The plugin folder of a profile is `~/.hermes/profiles/<profile>/plugins/`.

## 2. Make the key pair

On the bot host, run the script of the plugin. The script writes the private key to the file with the mode 600, and prints the public key:

```
python ~/.hermes/plugins/people-requester/make_keypair.py /etc/hermes/scout-requester.key
```

The terminal shows the public key, the base64 of the raw Ed25519 key. Note it down. The file holds the private key. The file stays on the bot host, outside the reach of the model.

## 3. Configure the plugin

In the config of the bot, under the plugin settings:

```yaml
plugins:
  entries:
    people-requester:
      settings:
        people_prefix: "mcp__home__people_work_"
        private_key: "/etc/hermes/scout-requester.key"
```

The prefix is the prefix of the tool names of the people server in Hermes. The part after the prefix is the name of the tool in the store. A list of prefixes names more than one server.

## 4. Register the public key

In the store, give the key the public key:

```
keys requester-key scout <public key>
```

The change writes an audit row with the fingerprint of the key. A new public key replaces the old one.

## 5. Enable the plugin

```
hermes plugins enable people-requester
```

Restart the bot.

## 6. Test it

- A write of the bot shows "set by the gateway" on the audit page of the store.
- A call of `review_action` without the plugin gives the error of the tool: "review_action needs a requester that the gateway sets. Install the people-requester plugin, see docs/howtos/hermes-requester.md. Do not set the requester yourself."

## 7. Key rotation

Make a new pair with the script, register the new public key with `keys requester-key`, and restart the bot. A proof of the old key fails with the new key, so the rotation is live as soon as the store holds the new key.

## What the plugin does not cover

A Hermes platform other than Telegram, A2A and cron gives no requester until the plugin knows it. A turn without a single sender gives no requester, also on the known platforms. Without the private key, the plugin deletes the requester inputs and signs nothing: the call goes on without a requester, and the audit shows "not given".
