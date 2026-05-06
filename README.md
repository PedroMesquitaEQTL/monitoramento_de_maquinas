# Dashboard HTML dinâmico do monitor de máquinas

Arquivos:
- `app_dashboard_monitor.py` → servidor HTTP local + API JSON + entrega do HTML
- `dashboard_monitor_maquinas_dinamico.html` → dashboard com o visual da imagem, ligado ao SQLite

## Como usar

1. Deixe o seu coletor `monitor_maquina.py` rodando para alimentar o `monitor.db`
2. Na mesma pasta, execute:

```bash
python app_dashboard_monitor.py
```

3. Abra no navegador:

```text
http://127.0.0.1:8765
```

## Observações

- O dashboard lê diretamente as tabelas:
  - `maquinas`
  - `snapshots_maquina`
  - `processos_ativos`
- O layout foi mantido no padrão visual da imagem:
  - cards no topo
  - abas
  - lista de máquinas
  - gráfico de uso
  - aplicativos abertos
  - aba de processos
  - aba de dimensionamento AWS

## Próximo upgrade recomendado no coletor

Para melhorar ainda mais o painel, vale adicionar no `processos_ativos`:
- `exe_path`
- `cmdline_json`
- `io_read_mb`
- `io_write_mb`
- `usuario`
- `parent_pid`

Com isso dá para mostrar o executável real e diferenciar melhor processo auxiliar, navegador, SAP e script Python.
