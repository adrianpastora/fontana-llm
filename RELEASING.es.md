[English](RELEASING.md) | Español

# Publicar versiones: chuleta para mantenedores

Son dos acciones distintas. No las confundas.

| Quiero… | Comando |
|---|---|
| Subir código al repositorio público de GitHub | `git push origin main` |
| Desplegar en el VPS | `git tag -a vX.Y.Z -m "..." && git push origin vX.Y.Z` |

**Subir `main` NO despliega.** Solo las etiquetas `v*` lanzan
`deploy-personal.yml`.

---

## Flujo de publicación al VPS

```bash
# 1. Make sure main is pushed first.
git push origin main

# 2. Annotated tag with a short message.
git tag -a vX.Y.Z -m "vX.Y.Z — what changes"

# 3. Push the tag. This triggers the deploy.
git push origin vX.Y.Z
```

Sigue la ejecución en https://github.com/adrianpastora/fontana-llm/actions. Tarda
entre 4 y 8 minutos.

---

## Repetir el despliegue sin cambiar de versión

Si el despliegue falló (un secreto roto, SSH caído) y quieres reintentarlo:

```bash
gh workflow run "Deploy Fontana (maintainer-personal SSH+Docker)"
```

O usa el botón **Run workflow** de la pestaña Actions.

---

## Despliegue por pull (recomendado): Portainer GitOps

GitHub no siempre puede llegar al servidor (la vía SSH depende de un nombre de
host público). Con un despliegue por pull, nada tiene que entrar desde fuera:

1. Cada etiqueta `v*` que se sube ejecuta `release-branch.yml`, que apunta la
   rama **`release`** a esa etiqueta.
2. En Portainer, abre el stack de Fontana y entra en los ajustes
   **Editor / Git**:
   - Repository reference: `refs/heads/release`
   - **GitOps updates**: activado, mecanismo **Polling**, intervalo `5m`
   - Activa **Re-pull image and redeploy** / **Force redeployment** para que
     la imagen se reconstruya.

   Deja las variables de entorno del stack como están, en particular
   `FREEAI_MASTER_KEY` y `POSTGRES_PASSWORD`.
3. Publica como siempre (`git tag -a vX.Y.Z … && git push origin vX.Y.Z`). En
   unos 5 minutos Portainer detecta que `release` se ha movido y vuelve a
   desplegar. Las migraciones se ejecutan al arrancar.

`deploy-personal.yml` (SSH) sigue ahí como vía opcional. Cuando
`DEPLOY_SSH_HOST` no se resuelve, se omite con un aviso en lugar de fallar.

## Monitorización

`healthcheck.yml` sondea `$HEALTHCHECK_URL/api/health` y `/v1/models` cada 30
minutos (3 intentos). Si falla, falla la ejecución y GitHub envía un correo al
propietario del repositorio. Define o cambia el destino con
`gh variable set HEALTHCHECK_URL --body https://…`. En un repositorio público
es gratis.

Tras un despliegue, ejecuta la prueba de humo con proveedores reales:

```bash
FREEAI_URL=https://… FREEAI_KEY=fai_… python scripts/smoke_test.py
```

---

## Elegir el número de versión

| Cambio desde la última etiqueta | Incremento |
|---|---|
| Solo corrección de errores, nada visible para el usuario | patch: `v0.7.X+1` |
| Funcionalidad nueva, sin romper nada | minor: `v0.X+1.0` |
| Algo se rompe | incremento minor en pre-1.0 y nota en el CHANGELOG |

---

## Errores comunes que conviene evitar

- Subir `main` y esperar a que se despliegue: no pasa nada, hay que etiquetar.
- Etiquetar antes de subir `main`: el VPS ejecuta `git reset --hard origin/main`,
  así que la etiqueta apuntaría a un commit que aún no está en el remoto y el
  despliegue publicaría código desfasado.
- Reutilizar una etiqueta existente (`v0.7.0` ya existe): no lo hagas; sube el
  número.
