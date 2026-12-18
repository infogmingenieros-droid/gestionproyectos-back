CREATE PROCEDURE `sp_cambiar_estado_proyecto`(IN p_proyecto BIGINT UNSIGNED,
 IN p_destino VARCHAR(20))
SQL SECURITY INVOKER
BEGIN
 DECLARE v_origen VARCHAR(20) DEFAULT NULL;
 DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;
 SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
 START TRANSACTION;
 SELECT estado_codigo INTO v_origen FROM proyecto WHERE id=p_proyecto FOR UPDATE;
 IF v_origen IS NULL THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Proyecto inexistente.'; END IF;
 IF NOT EXISTS(
  SELECT 1 WHERE (v_origen='PENDIENTE' AND p_destino IN ('EN_CURSO','INCONCLUSO','ARCHIVADO'))
   OR (v_origen='EN_CURSO' AND p_destino IN ('PENDIENTE','COMPLETADO','INCONCLUSO','ARCHIVADO'))
   OR (v_origen IN ('COMPLETADO','INCONCLUSO') AND p_destino IN ('EN_CURSO','ARCHIVADO'))
 ) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Transicion de proyecto no permitida.'; END IF;
 IF p_destino='EN_CURSO' AND NOT EXISTS(SELECT 1 FROM proyecto_miembro pm JOIN trabajador t ON t.id=pm.trabajador_id AND t.activo=1
 WHERE pm.proyecto_id=p_proyecto AND pm.activo=1 AND pm.rol_proyecto='RESPONSABLE') THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='El proyecto requiere un responsable activo.';
 END IF;
 IF p_destino='INCONCLUSO' AND EXISTS(
  SELECT 1 FROM actividad a
  LEFT JOIN proyecto_estado_actividad s ON s.proyecto_id=a.proyecto_id AND s.estado_codigo=a.estado_codigo
  LEFT JOIN estado_actividad_definicion d ON d.proyecto_id=a.proyecto_id AND d.estado_codigo=a.estado_codigo
  LEFT JOIN estado_actividad e ON e.codigo=a.estado_codigo
  WHERE a.proyecto_id=p_proyecto
  AND COALESCE(s.categoria,d.categoria,IF(e.terminal=1,'closed','active'))<>'closed'
 ) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='El proyecto conserva actividades abiertas.'; END IF;
 IF p_destino='COMPLETADO' THEN
  IF EXISTS(
   SELECT 1 FROM actividad a
   LEFT JOIN proyecto_estado_actividad s ON s.proyecto_id=a.proyecto_id AND s.estado_codigo=a.estado_codigo
   LEFT JOIN estado_actividad_definicion d ON d.proyecto_id=a.proyecto_id AND d.estado_codigo=a.estado_codigo
   LEFT JOIN estado_actividad e ON e.codigo=a.estado_codigo
   WHERE a.proyecto_id=p_proyecto
   AND COALESCE(s.categoria,d.categoria,IF(e.terminal=1,'closed','active'))<>'closed'
  ) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Todas las tareas y subtareas vigentes deben pertenecer a Cerrado.'; END IF;
  IF NOT EXISTS(SELECT 1 FROM v_actividad_hoja WHERE proyecto_id=p_proyecto AND estado_codigo<>'CANCELADA') THEN
   SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='El proyecto no tiene trabajo completado para justificar su finalizacion.';
  END IF;
  IF EXISTS(SELECT 1 FROM v_estado_entregable WHERE proyecto_id=p_proyecto AND obligatorio=1 AND estado_revision<>'APROBADO') THEN
   SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Hay entregables obligatorios sin aprobar en su ultima version.';
  END IF;
 END IF;
 IF v_origen IN ('COMPLETADO','INCONCLUSO') AND EXISTS(SELECT 1 FROM asignacion_proyecto
 WHERE proyecto_id=p_proyecto AND anulada=0 AND fecha_fin>=CURDATE()) THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Anule o reprograme las reservas futuras antes de reabrir el proyecto.';
 END IF;
 UPDATE proyecto SET estado_codigo=p_destino,actualizado_en=UTC_TIMESTAMP() WHERE id=p_proyecto;
 COMMIT;
END