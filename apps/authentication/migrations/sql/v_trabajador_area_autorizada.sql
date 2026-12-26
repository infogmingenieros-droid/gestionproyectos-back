CREATE SQL SECURITY INVOKER VIEW v_trabajador_area_autorizada AS
SELECT ta.trabajador_id, ta.area_id
FROM trabajador_area ta
JOIN trabajador t ON t.id = ta.trabajador_id
JOIN area a ON a.id = ta.area_id AND a.activa = 1
WHERE t.activo = 1;
