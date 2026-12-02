Usage manage cli examples:

 ```bash
   # Create invitation link
   python -m scripts.manage_cli invite -e user@example.com

   # Create reset link (user must be registered)
   python -m scripts.manage_cli reset -e user@example.com

   # Die Base-URL kommt aus LEANCHAT_PUBLIC_BASE_URL (.env) bzw. data/app_config.json und wird
   # nur mit -u ueberschrieben; sie traegt keinen Port, weil Caddy TLS + Hostname terminiert.
 ```