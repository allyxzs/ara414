BEGIN;
CREATE TABLE pedidos (
  id INTEGER PRIMARY KEY,
  usuario_id INTEGER NOT NULL REFERENCES usuarios(id),
  total_centavos INTEGER NOT NULL
);
COMMIT;
