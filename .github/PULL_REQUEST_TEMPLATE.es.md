[English](PULL_REQUEST_TEMPLATE.md) | Español

<!--
Gracias por el PR. Mantén la descripción concisa: quien revise debería poder
entender qué ha cambiado y por qué sin leer cada fragmento del diff.

Si se trata de una corrección de seguridad, coordínala primero mediante un
Security Advisory privado (consulta SECURITY.es.md) en lugar de abrir un PR público.
-->

## Resumen

<!-- Una o dos frases. Qué ha cambiado, por qué y quién lo ha pedido. -->

## Lista de comprobación

- [ ] He abierto un issue antes si el cambio no es trivial
- [ ] `pytest` pasa en local (`cd backend && pytest`)
- [ ] El comportamiento nuevo está cubierto por al menos un test
- [ ] He actualizado la documentación si ha cambiado un endpoint público, una variable de configuración o una variable de entorno
- [ ] No queda ningún `console.log`, `print()` ni código de depuración olvidado
- [ ] No hay secretos en el diff (tampoco en los fixtures de test)
- [ ] Los mensajes de commit están en modo imperativo, con un cuerpo separado por una línea en blanco si hace falta

## Notas de pruebas

<!-- ¿Cómo lo has verificado? -->

## Issues relacionados

<!-- Closes #123 / Related to #456 -->
