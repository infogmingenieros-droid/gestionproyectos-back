# Requerimientos y reglas de negocio

Documento técnico alineado con el backend actual (`config/urls.py`, `apps/*`). Solo existen **2 roles globales**: **Administrador** (`ADMINISTRADOR`) y **Trabajador** (`TRABAJADOR`). La coordinación/supervisión opera como **rol interno del proyecto** (`RESPONSABLE`, `REVISOR`, frente a `COLABORADOR`).

## Estados

- ✅ completo y verificado en el código
- 🟡 parcial (indica en `Nota` qué falta o la diferencia detectada)
- ⬜ pendiente (sin implementación verificada en el backend)

## Convenciones

- Los endpoints del backend están bajo `/api/`. Las referencias a frontend se indican explícitamente en `Nota` cuando aplica.
- Todo error de API retorna un mensaje en español claro sin trazas internas; el detalle técnico queda en logs.
- No se afirma entrega en bandeja de entrada para correos: el backend solo distingue estados del proveedor (`pending`, `sending`, `accepted`, `failed`, `unknown`).

---

## Cuentas y accesos

| Actividad                                                          | Trabajador   | Administrador | Estado | Nota                                                                                                                                                                              |
| ------------------------------------------------------------------ | ------------ | ------------- | ------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Registrar usuario (flujo rápido sin áreas obligatorias en el alta) | No           | Sí            | 🟡     | Backend completo en `POST /api/auth/admin/invitations/` (`area_ids` tiene `default=list`). Frontend no verificable desde este repo.                                               |
| Registrar `ADMINISTRADOR` sin áreas                                | No aplica    | Sí            | ✅     | `register_account` e `InvitationSerializer` fuerzan `area_ids = []` y envían la invitación.                                                                                       |
| Registrar `TRABAJADOR` sin áreas y dejar invitación pendiente      | No           | Sí            | ✅     | Crea la cuenta con `active=False` y `delivery_status="pending"` hasta asignar áreas activas.                                                                                      |
| Enviar / reenviar invitación de activación                         | No           | Sí            | 🟡     | Requiere áreas activas para `TRABAJADOR`. Solo confirma aceptación del proveedor (`accepted`), no entrega en buzón; `failed` consume el token y `unknown` indica no confirmación. |
| Listar cuentas y ver estado de invitaci?n                          | No           | S?            | ?     | `GET /api/auth/admin/accounts/`. |
| Listar solicitudes de recuperación de contraseña                   | No           | Sí            | ✅     | `GET /api/auth/admin/recovery-requests/`.                                                                                                                                         |
| Solicitar recuperación de contraseña                               | Sí (público) | Sí (público)  | 🟡     | `POST /api/auth/recovery-requests/` usa `EmailSerializer` sin exigir `@gmail.com`; sí aplica cuota de 5 envíos diarios.                                                           |
| Límite de 5 envíos diarios (invitación / recuperación)             | Aplica       | Aplica        | ✅     | `consume_send_quota` usa ventana de día calendario en `America/Lima` por cuenta y scope (`activation`/`recovery`).                                                                |
| Vigencia de enlaces temporales (24 h)                              | Aplica       | Aplica        | ✅     | `AUTH_LINK_HOURS=24` por defecto; tokens de `activation` y `reset` se revocan al emitir uno nuevo o al consumirse.                                                                |
| Dominio `@gmail.com` en alta, perfil propio y ficha                | Aplica       | Aplica        | ✅     | Centralizado en `apps/workers/validators.py`.                                                                                                                                     |

## Organización (áreas y especialidades)

| Actividad                                            | Trabajador | Administrador | Estado | Nota                                                                                               |
| ---------------------------------------------------- | ---------- | ------------- | ------ | -------------------------------------------------------------------------------------------------- |
| Ver áreas y especialidades                           | Sí         | Sí            | ✅     | `GET /api/organization/areas/` y `GET /api/organization/specialties/` requieren `IsAuthenticated`. |
| Listar opciones de áreas activas para administración | No         | Sí            | ✅     | `GET /api/auth/admin/areas/` requiere `IsAdministrator`.                                           |
| Crear, editar y renombrar áreas y especialidades     | No         | Sí            | ✅     | `AreaViewSet` y `SpecialtyViewSet` exigen `IsAdministrator` en escritura.                          |
| Eliminar áreas o especialidades                      | No         | No            | ✅     | `destroy` lanza `MethodNotAllowed` (405) en ambos catálogos.                                       |

## Trabajadores y perfil

| Actividad                                                                                        | Trabajador | Administrador | Estado | Nota                                                                                                                      |
| ------------------------------------------------------------------------------------------------ | ---------- | ------------- | ------ | ------------------------------------------------------------------------------------------------------------------------- |
| Ver listado y detalle de trabajadores                                                            | Sí         | Sí            | 🟡     | `WorkerViewSet` permite `list`/`retrieve` a cualquier usuario autenticado (`IsAuthenticated`), no solo a `ADMINISTRADOR`. |
| Crear y editar ficha de trabajador (nombre, correo `@gmail.com`, horas semanales, áreas, estado) | No         | Sí            | ✅     | `WorkerViewSet` exige `IsAdministrator` en escritura.                                                                     |
| Inactivar trabajador (revoca acceso y conserva tareas)                                           | No         | Sí            | ✅     | `active=False` bloquea `AccessTokenAuthentication` y `refresh_view`; no borra ni reasigna tareas automáticamente.         |
| Gestionar especialidades de un trabajador (admin)                                                | No         | Sí            | ✅     | `GET/POST/DELETE /api/workers/<id>/specialties/` y `PATCH /api/workers/<id>/specialties/<specialty_id>/`.                 |

## Equipos

| Actividad                                                             | Trabajador | Administrador | Estado | Nota                                                                                                                                                        |
| --------------------------------------------------------------------- | ---------- | ------------- | ------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Ver equipos e integrantes (`list`, `retrieve`, `mine`, `GET members`) | Sí         | Sí            | ✅     | `mine` filtra a equipos con membresía activa cuando el usuario no es `ADMINISTRADOR`.                                                                       |
| Crear, editar y desactivar/eliminar equipos                           | No         | Sí            | ✅     | Si está asociado a proyectos, `ProtectedError` impide borrarlo y exige desactivarlo.                                                                        |
| Agregar o retirar integrantes                                         | No         | Sí            | ✅     | Un equipo activo requiere mínimo 2 integrantes activos al activarse o retirar miembros. Retirar fija `left_date` y no saca al usuario de proyectos activos. |
| Validar pertenencia de área del integrante al agregar al equipo       | No aplica  | No validado   | ⬜     | `add_team_member` no valida que el trabajador pertenezca a `team.area`.                                                                                     |
| Alcance multidisciplinario de equipos                                 | No aplica  | No existe     | ⬜     | `Team.area` es FK obligatoria a una sola área y el modelo es `managed = False`.                                                                             |

## Convocatorias y publicaciones

| Actividad                                       | Trabajador     | Administrador | Estado | Nota                                                                                                                                                                                                           |
| ----------------------------------------------- | -------------- | ------------- | ------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Ver convocatorias                               | Sí (filtradas) | Sí (todas)    | ✅     | Trabajador solo ve `ABIERTA` vigentes, con cupos, en sus áreas activas y proyectos abiertos. Admin dispara cierre automático al leer.                                                                          |
| Ver opciones de publicación                     | Sí             | Sí            | ✅     | `GET /api/publications/options/`.                                                                                                                                                                              |
| Crear, editar y cambiar estado de convocatorias | No             | Sí            | ✅     | Transiciones: `BORRADOR -> {ABIERTA, CANCELADA}`, `ABIERTA -> {CERRADA, CANCELADA}`.                                                                                                                           |
| Postularse a convocatoria                       | Sí             | No            | ✅     | `apply_publication` exige `TRABAJADOR` (403 a `ADMINISTRADOR`). Valida vigencia, no membresía activa, no postulación previa, nivel mínimo de especialidades y `horas_disponibles` (`v_disponibilidad_actual`). |
| Protección de cupos concurrentes y auto-cierre  | Aplica         | Aplica        | ✅     | Usa `select_for_update()` sobre `ProjectPublication`. Cierra automáticamente al llenar la última vacante; los vencimientos se cierran al leer como admin (`_auto_close_publications`), sin cron/job.           |

## Proyectos

| Actividad                                                                                                   | Trabajador                      | Administrador                   | Estado | Nota                                                                                                                                                                                                                                    |
| ----------------------------------------------------------------------------------------------------------- | ------------------------------- | ------------------------------- | ------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Ver listado y detalle de proyectos                                                                          | Sí (autorizados)                | Sí (todos no archivados)        | ✅     | Trabajador ve proyectos de sus áreas activas donde es miembro activo, miembro de equipo asignado o proyecto `available=True` (no revocado).                                                                                             |
| Crear proyecto                                                                                              | No                              | Sí                              | ✅     | Exige exactamente 1 área activa. El admin creador se agrega como `ProjectMember` activo con rol `RESPONSABLE`.                                                                                                                          |
| Editar, archivar o cambiar configuración/ciclo de vida                                                      | No                              | Sí                              | ✅     | `update_project`, `archive_project`, `set_project_contribution`, `set_project_lifecycle`, `change_project_state` y `reopen_project` exigen `require_admin` sin requerir membresía en el proyecto. No permite editar proyectos cerrados. |
| Administrar participantes (trabajadores/equipos) y roles internos (`COLABORADOR`, `RESPONSABLE`, `REVISOR`) | No                              | Sí                              | ✅     | `POST /api/projects/<id>/members/` y `PUT /api/projects/<id>/members/<worker_id>/role/` exigen `require_admin`.                                                                                                                         |
| Configurar estados y plantillas de estados del proyecto                                                     | No                              | Sí                              | ✅     | `create/update/delete/replace_project_estado`, `TaskStatusTemplatesView` y `PATCH task-states/` exigen `ADMINISTRADOR`.                                                                                                                 |
| Marcar o desmarcar favorito                                                                                 | Sí                              | Sí                              | ✅     | Sobre proyectos visibles para el usuario.                                                                                                                                                                                               |
| Ordenamiento en sidebar (admin por área / trabajador lista plana)                                           | Frontend pendiente de confirmar | Frontend pendiente de confirmar | 🟡     | El backend expone `areas`, `lifecycle_state` y `sidebar_assigned`; la agrupación visual por área o lista plana corresponde al frontend.                                                                                                 |

## Tareas (interno del proyecto)

| Actividad                                           | Trabajador                                                                           | Administrador                                          | Estado | Nota                                                                                                                                                                                                                              |
| --------------------------------------------------- | ------------------------------------------------------------------------------------ | ------------------------------------------------------ | ------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Ver tareas del proyecto                             | Sí (propias/asignadas)                                                               | Sí (todas no archivadas)                               | ✅     | `visible_tasks` filtra por `responsible` o `TaskAssignee` para `TRABAJADOR`.                                                                                                                                                      |
| Crear tarea (solo `name` obligatorio)               | Solo integrante activo con `worker_create=True` o rol `RESPONSABLE`/`REVISOR`        | Solo integrante activo con rol `RESPONSABLE`/`REVISOR` | 🟡     | `can_create_tasks` exige membresía activa y sin bypass global para admin. En `project_snapshots` (listado), el campo informativo `permissions.create_tasks` y `assign_tasks` sí devuelve `True` para admin aunque no sea miembro. |
| Asignar tareas a otros integrantes al crear         | Solo si es `RESPONSABLE`/`REVISOR` activo                                            | Solo si es `RESPONSABLE`/`REVISOR` activo              | ✅     | Si no es supervisor interno, solo puede auto-asignarse; intentar asignar a terceros devuelve 403.                                                                                                                                 |
| Modificar tarea (título, fechas, prioridad, estado) | Integrante activo asignado con `worker_edit=True`, o `RESPONSABLE`/`REVISOR` activo  | Solo `RESPONSABLE`/`REVISOR` activo                    | 🟡     | `edit_task` aplica `require_task_permission` (sin bypass global para admin). Sin embargo, editar `description`, `responsible_id` o `responsible_ids` exige además `require_admin(user)`.                                          |
| Eliminar (archivar) tarea y subárbol                | Solo integrante activo                                                               | Solo integrante activo                                 | ✅     | `require_task_deletion` exige `ProjectMember.active=True` sin bypass global para admin. Archiva lógicamente (`archived=True`) y borra relaciones/dependencias.                                                                    |
| Mover tarea / cambiar estado en tablero             | Integrante activo asignado con `worker_state=True`, o `RESPONSABLE`/`REVISOR` activo | Solo `RESPONSABLE`/`REVISOR` activo                    | ✅     | `move_task` y `change_task_state` aplican `require_task_permission` sin bypass global para admin.                                                                                                                                 |
| Gestionar dependencias (`FS`, `SS`, `FF`, `SF`)     | No                                                                                   | Sí                                                     | ✅     | `TaskDependenciesView` y `manage_dependency` exigen `IsAdministrator` / `require_admin`. Valida ciclos.                                                                                                                           |
| Vistas tipo ClickUp (Kanban, Gantt, Overview)       | Frontend pendiente de confirmar                                                      | Frontend pendiente de confirmar                        | 🟡     | Backend provee endpoints de tablero/orden (`move`), calendario/fechas/dependencias, `dashboard/*` y `charts/`. La presentación visual vive en frontend.                                                                           |

## Configuración propia

| Actividad                                                                  | Trabajador               | Administrador            | Estado | Nota                                                                                                       |
| -------------------------------------------------------------------------- | ------------------------ | ------------------------ | ------ | ---------------------------------------------------------------------------------------------------------- |
| Editar datos personales, correo `@gmail.com`, horas semanales y contraseña | Sí                       | Sí                       | ✅     | `PATCH /api/auth/me/` con `MeUpdateSerializer`.                                                            |
| Marcar especialidades propias desde el catálogo (nivel 1–3)                | Sí                       | Sí                       | ✅     | `GET /api/workers/me/specialty-options/` y CRUD en `/api/workers/me/specialties/`. No permite texto libre. |

---

## Resumen de reglas de negocio críticas (`RN`)

| ID    | Regla                                                           | Estado | Evidencia / Nota                                                                                                                                              |
| ----- | --------------------------------------------------------------- | ------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| RN-01 | Dominio `@gmail.com` en alta, perfil y ficha                    | 🟡     | `apps/workers/validators.py`. Falta aplicar o confirmar en `POST /api/auth/recovery-requests/` (`EmailSerializer`).                                           |
| RN-02 | Prohibición de borrar áreas y especialidades                    | ✅     | `AreaViewSet.destroy` y `SpecialtyViewSet.destroy` retornan 405.                                                                                              |
| RN-05 | Vigencia de 24 h para tokens de activación y reset              | ✅     | `AUTH_LINK_HOURS = 24` en `config/settings.py`.                                                                                                               |
| RN-06 | Mínimo 2 integrantes activos en equipos activos                 | ✅     | `TeamSerializer.validate` y `remove_team_member` en `apps/teams/`.                                                                                            |
| RN-07 | Salir de un equipo no elimina de proyectos activos              | ✅     | `remove_team_member` solo actualiza `left_date`.                                                                                                              |
| RN-08 | Inactivar trabajador revoca acceso y conserva tareas            | ✅     | `account_eligible` bloquea acceso; sin reasignación/borrado automático.                                                                                       |
| RN-09 | Auto-cierre de convocatorias vencidas o llenas                  | 🟡     | Llenas se cierran al postularse; vencidas se cierran al leer como admin (`_auto_close_publications`). Sin job programado.                                     |
| RN-10 | Postulación única y bloqueo a integrantes activos               | ✅     | `apply_publication` en `apps/publications/services.py` con `select_for_update()`.                                                                             |
| RN-11 | Auto-asignación si no es supervisor interno                     | ✅     | `create_task` en `apps/projects/services/tasks.py`.                                                                                                           |
| RN-12 | Membresía activa obligatoria en tareas (sin bypass admin)       | ✅     | `can_create_tasks`, `require_task_permission`, `require_task_deletion` en `apps/projects/services/access.py`.                                                 |
| RN-13 | Solo `name` obligatorio al crear tarea                          | ✅     | `TaskCreateSerializer` y `create_task` en `apps/projects/`.                                                                                                   |
| RN-14 | Especialidades propias restringidas al catálogo                 | ✅     | `WorkerSpecialtyTargetSerializer` valida PK contra `Specialty`.                                                                                               |
| RN-15 | Asignación de rol interno `RESPONSABLE`/`REVISOR`/`COLABORADOR` | ✅     | `PUT /api/projects/<id>/members/<worker_id>/role/` (`set_project_member_role`).                                                                               |
| RN-16 | Alcance multidisciplinario de equipos                           | ⬜     | `Team.area` es FK única obligatoria (`managed = False`).                                                                                                      |
| RN-18 | Edición de `description`/`responsible_id(s)` en `edit_task`     | 🟡     | Además de permisos internos del proyecto, `edit_task` exige `require_admin(user)`. Confirmar si un supervisor `TRABAJADOR` debería poder editar estos campos. |
