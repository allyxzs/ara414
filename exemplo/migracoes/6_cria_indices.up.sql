BEGIN;
CREATE INDEX IF NOT EXISTS idx_pedidos_usuario
  ON pedidos (usuario_id);
COMMIT;
