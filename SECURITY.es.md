[English](SECURITY.md) | Español

# Política de seguridad

## Cómo informar de una vulnerabilidad

**No abras una issue pública en GitHub para informes sensibles desde el
punto de vista de la seguridad.** Abre un aviso privado desde
[GitHub → Security → Report a vulnerability](../../security/advisories/new).
Queda registrado, viaja cifrado y nos permite coordinar la corrección y un
CVE sin filtrar antes el problema.

Por favor, incluye:

- Una descripción clara del problema y de su impacto.
- Los pasos para reproducirlo o una petición de prueba de concepto, si la tienes.
- El hash del commit o la etiqueta en la que lo observaste.
- Tu nombre o alias, si quieres que te demos el crédito.

Acusaré recibo del informe en unos pocos días, trabajaré contigo en la
corrección y en un calendario, y te daré el crédito en las notas de la
versión, salvo que prefieras permanecer en el anonimato.

## Versiones con soporte

Fontana está en fase pre-1.0 y evoluciona en `main`. Las correcciones llegan
a `main`; no hay ramas LTS. Si operas una revisión antigua, actualiza antes
de pedir un backport.

## Modelo de amenazas y exclusiones

Fontana está pensado para alojarse por cuenta propia detrás de un proxy
inverso y para un único equipo. Frente a esto el proyecto se defiende de
forma activa:

- Toma de control de una instancia recién creada por parte de un tercero. El
  endpoint del primer administrador exige siempre un token de arranque de un
  solo uso en la cabecera `X-Bootstrap-Token`. En el modo por defecto, el
  frontend lee ese token de `GET /api/setup/bootstrap-token` (solo para
  peticiones desde loopback), de modo que una instalación normal en localhost
  no necesita pegar ningún token a mano. Si la instancia queda expuesta a
  internet en el primer arranque, define `FREEAI_REQUIRE_BOOTSTRAP_HEADER=true`:
  entonces el endpoint de loopback se rechaza y hay que copiar de los logs del
  servidor a la interfaz tanto la clave maestra de cifrado como el token de
  arranque.
- Filtraciones entre usuarios (las claves de proveedor, las claves de cliente
  y las analíticas se acotan por usuario en la capa de repositorio).
- SSRF a través de bloques de contenido `image_url` (solo se aceptan URI
  `data:`).
- Fuerza bruta sobre el inicio de sesión (con límite de peticiones por
  `(IP, username)`).
- Denegación de servicio mediante cuerpos de petición grandes (tope de 10 MB
  en JSON y de 25 MB en subidas de audio, con topes estrictos de tamaño por
  mensaje).
- Exposición de secretos a través de los cuerpos de error de los proveedores
  (se sanean antes de llegar al cliente).
- Ataques en cadena sobre el hash de la caché o la falsificación de JWT a
  partir de un único secreto filtrado (la clave maestra de cifrado y el
  secreto JWT son independientes).
- Errores de configuración habituales en el despliegue por defecto con
  compose: Postgres solo escucha en `127.0.0.1` y la CSP y otras cabeceras de
  seguridad están activas de serie. El `docker-compose.yml` incluido usa una
  contraseña de Postgres **pública por defecto** cuando `POSTGRES_PASSWORD` no
  está definida: sirve solo para localhost; define un secreto robusto en
  `.env` antes de que cualquier red no confiable pueda alcanzar el host.

Exclusiones: cosas de las que *no* nos defendemos y que debes resolver en una
capa por encima de Fontana si te importan:

- DDoS en la capa de red. Ponlo detrás de una CDN o un WAF.
- Administradores malintencionados. Los administradores lo ven todo por diseño.
- Compromiso de la máquina anfitriona o del daemon de Docker.
- Proveedores que filtren tus prompts. Enviamos el prompt tal cual.

## Gestión de secretos

No los compartas nunca en público; si los pegas en un log, rótalos:

- `FREEAI_MASTER_KEY`: cifra en reposo las claves de API de los proveedores.
- `FREEAI_JWT_SECRET` (o `data/.jwt_secret`): firma los tokens de acceso.
- `FREEAI_ADMIN_TOKEN`: autenticación de administrador heredada, si la usas.
- `POSTGRES_PASSWORD`: contraseña de la base de datos.
- El token de arranque de un solo uso que se imprime en el primer inicio.
- Las claves de API de los proveedores guardadas en la interfaz.

Rotar la clave maestra invalida hoy todas las claves de proveedor guardadas
(ya no se pueden descifrar). Si la rotas, planifica volver a introducirlas.

## Calendario de divulgación responsable

Me marco estos plazos:

- **Acuse de recibo** en 3 días.
- **Triaje y evaluación de la gravedad** en 7 días.
- **Corrección y publicación** en 30 días para todo lo que se califique como
  alto o superior, antes si es crítico.

Los hallazgos de gravedad baja pueden agruparse en la siguiente versión.
