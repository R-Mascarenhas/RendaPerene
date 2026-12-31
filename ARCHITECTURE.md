# Arquitetura do RendaPerene

## Visão geral

O RendaPerene é uma aplicação Python e Streamlit para acompanhar carteiras de investimentos brasileiros (B3) e planejar a aposentadoria. Os dados das carteiras são mantidos em arquivos SQLite locais; a aplicação importa planilhas da B3, obtém dados de mercado por integrações públicas existentes e apresenta a interface em português brasileiro.

A aplicação prioriza o armazenamento local. Ela não utiliza banco de dados em nuvem, autenticação de usuários, telemetria ou scraping automatizado do portal da B3.

### Backup opcional no Google Drive (#58)

A [ADR-0001](docs/adr/0001-optional-google-drive-backup.md) define as decisões de autorização,
proteção e recuperação. O recurso mantém os SQLite locais como fonte autoritativa e reutiliza
os mecanismos existentes de snapshot, validação e publicação com rollback.

Os módulos ficam em `core/cloud_backup/` (modelos, pacote, estado e adaptadores),
`services/cloud_backup/` (coordenação e execução) e `views/cloud_backup/` (interface e popup).
Os protocolos permanecem em `core/ports.py`; `app.py` conecta as implementações de produção.

`CloudBackupService` coordena seleção, descoberta e envio. `CloudBackupRuntime` executa uma
operação por vez fora do Streamlit; um fragmento acompanha os resultados e agenda as verificações.
O runtime é compartilhado entre abas, mas resultados e erros de inspeção/restauração ficam
vinculados à sessão que iniciou a operação e são consumidos uma única vez. Verificações
automáticas posteriores não apagam esses resultados nem trocam a carteira ativa de outras abas.
A prévia guarda apenas metadados; os bytes baixados são descartados após inspecionar e o pacote
é baixado e validado novamente ao confirmar a recuperação.
Cada aba compara suas preferências renderizadas com os valores persistidos; mudanças salvas em
outra aba atualizam os campos, sem descartar edições locais por uma simples verificação automática.
Os campos enviam edições imediatamente ao estado da sessão, fora de um formulário em lote;
a persistência e a ativação continuam exigindo clicar em **Salvar preferências**.
`CloudBackupStateStore` publica preferências não secretas por conta em `cloud-backup-state.json`,
com gravação atômica e lock entre processos. `SystemCredentialVault` mantém tokens no cofre do SO.
Após OAuth, a credencial é gravada no cofre antes de consultar a identificação da conta;
falhas operacionais nessa consulta mantêm a retomada pendente, sem repetir consentimento.
As seleções persistidas vinculam nomes locais aos UUIDs autorizados; substituir ou recriar uma
identidade exige nova confirmação. Salvar a seleção com o backup ativado autoriza os envios,
independentemente de recuperar ou ignorar as cópias remotas. A conclusão da consulta ao Drive
é apenas estado em memória; o antigo campo persistido `discovery_complete` é aceito sem bloquear
os envios, esteja ausente, falso ou verdadeiro. A pendência de remoção de credenciais também é persistida,
impedindo retomada automática enquanto o usuário não concluir a operação. Falhas temporárias na
descoberta mantêm uma tentativa pendente para a próxima verificação agendada. Uma consulta
bem-sucedida permite enviar as carteiras configuradas no mesmo ciclo, respeitando o intervalo
de 10 minutos contado pelo relógio monotônico; listagens incompletas não autorizam upload.
O agendamento conta o intervalo após concluir conexão, configuração ou verificação. Um contador
persistido de uma inicialização anterior é rebaseado na retomada, sem pular o primeiro ciclo.

`BrowserAuthorization` entrega a URL de consentimento somente à sessão que iniciou a conexão.
A interface abre o popup no clique e o direciona ao Google quando a URL está pronta, com link
alternativo e cancelamento. O backend mantém listener loopback, verificador PKCE e troca de tokens.
Os eventos `google_oauth.*` registram as etapas sem URLs, códigos, tokens ou dados da conta.

`GoogleDriveBackupProvider` usa listagem paginada e `appProperties` para identificar a pasta e
cada par carteira/instalação; atualiza pelo ID do arquivo, sem exclusão prévia nem horário local.
Se duas instalações criarem pastas simultaneamente, a listagem consulta todas as pastas marcadas
e novos arquivos usam o menor ID, preservando os backups existentes. Erros operacionais do Drive,
inclusive HTTP 403 por quota ou permissões de arquivo, permitem nova tentativa sem perder a conexão.
A seleção rejeita cópias locais com a mesma identidade para evitar sobrescritas entre elas.
O estado `sent_remote` guarda ID e versão retornados no último envio, separados do fingerprint
local em `sent`. A aplicação só pula o envio se ambos continuarem iguais. Alterar ou substituir
a cópia remota provoca reparo; estados antigos sem `sent_remote` reenviam uma vez para fixar a versão.
`LocalBackupService.create_cloud_backup()` cria o snapshot completo em `backups/.cloud-snapshot.tmp`,
sem publicar um backup local sem criptografia. Um lock exclusivo protege a área durante o
empacotamento; a inicialização remove resíduos de processos encerrados sem tocar em operações
ativas ou backups locais. A conclusão e as falhas normais também removem os temporários.
`core/cloud_backup/package.py` gera ZIPs `.rpbc`, com `package_kind=rendaperene-cloud-backup`,
`cloud_format_version=1`, manifesto, metadados e um SQLite. A restauração valida estrutura,
limites, hashes, identidade e schema; o formato criptografado `.rpb` permanece independente.

`LocalRestoreService` fixa destino, identidade recebida, identidade substituída, geração e
conteúdo locais. Revalida essas condições sob lock antes de publicar, preservando cópia anterior
e rollback. Um identificador já instalado em outro arquivo impede duplicação. Todas as tabelas,
inclusive decisões sobre proventos, participam do snapshot e da detecção de mudanças no conteúdo.
Não há nova migração do schema das carteiras para essa integração.

O [guia de configuração](docs/google-drive-setup.md) descreve a preparação de
`GOOGLE_OAUTH_CLIENT_JSON` pelo workflow, o empacotamento e a validação em Windows e Ubuntu.

## Execução e composição

A interface requer Streamlit 1.55.0 ou superior, conforme `pyproject.toml`. Esse mínimo
suporta abas com `on_change="rerun"` e estado `.open`, além de `width="stretch"` e
`height="content"` para dimensionar os componentes e o histórico.

O `app.py` é a raiz de composição. Ele:

1. seleciona e inicializa o banco de dados da carteira ativa;
2. configura o Streamlit;
3. conecta os adaptadores de produção da carteira, do planejamento, do processamento da B3 e dos dados de mercado com cache;
4. inicializa o estado da sessão; e
5. direciona para as três telas principais: Dashboard, Ativos e Planejamento.

O RendaPerene possui apenas execução local. O banco ativo é `portfolio.db` ou outro arquivo `.db`
selecionado na barra lateral, sempre dentro do diretório gravável do usuário. Os pacotes nativos
iniciam o servidor Streamlit somente em `127.0.0.1`.

A execução pelo código a partir da raiz usa `.streamlit/config.toml`, com
`browser.gatherUsageStats=false` para desativar as estatísticas de uso do Streamlit.
O launcher dos pacotes nativos mantém a mesma opção explícita na linha de comando.

Execute a aplicação com:

```bash
venv/bin/streamlit run app.py
```

### Encerramento da execução instalada

Somente a execução empacotada inicia o monitor de conexões de
`core/utils/session.py`. Depois de observar uma conexão ativa, duas verificações consecutivas
sem conexões, espaçadas por cinco segundos, encerram o processo. Uma conexão remanescente em
outra aba impede o encerramento. A perda de conexão é uma aproximação do fechamento da aba;
não há detecção inequívoca do fechamento pelo navegador.

Um intervalo superior a 15 segundos entre verificações, medido pelo relógio monotônico ou pelo
relógio de parede, é tratado como possível suspensão, hibernação ou atraso do monitor. Nesse
caso, a contagem anterior é descartada e inicia uma tolerância de 120 segundos para reconexão,
medida exclusivamente pelo relógio monotônico. Retrocessos no relógio de parede também concedem
essa proteção; ajustes no relógio não antecipam o vencimento da tolerância. Uma nova pausa
reinicia o prazo. Uma conexão ainda presente na primeira verificação após a pausa pode estar
obsoleta: a tolerância só é cancelada quando se observa uma ausência de conexões seguida de
uma conexão ativa. A partir daí, o fechamento volta às duas verificações normais.

Sem reconexão, o processo encerra ao vencer a tolerância, desde que existam duas verificações
consecutivas sem conexões. Fechar a aba durante a recuperação pode aguardar o restante do prazo.
A solução é uma proteção por tempo entre verificações, sem notificações nativas de energia;
a hibernação real e o comportamento do navegador ainda exigem validação no Windows.

### Logging

O módulo `core/logging_config.py` concentra a configuração de logging atrás da interface
`configure_logging(logs_dir)`. `run_app.py` a executa antes de iniciar o Streamlit e `app.py` a
reaplica no início de cada execução do script. A configuração substitui somente os handlers que ela
própria instalou, evitando duplicação nos reruns sem remover handlers internos do Streamlit.

`APP_ENV=dev` seleciona `DEBUG`; qualquer outro valor seleciona `INFO` para `stdout`.
Um `RotatingFileHandler` sempre registra eventos da aplicação de nível `WARNING`, `ERROR` e
`CRITICAL` em `logs/rendaperene.log`, sob a raiz de dados local, com 5 MiB por arquivo e três
backups. `LOG_TO_FILE=true`, sem distinção entre maiúsculas e minúsculas, inclui também `INFO`
e, com `APP_ENV=dev`, `DEBUG` nesse arquivo. Valores ausentes, `false` ou desconhecidos mantêm
a gravação de avisos e erros. Falhas de criação preservam a saída padrão e não impedem a
inicialização. Os padrões são `prod` e `false`, inclusive no workflow de distribuição.
O namespace `core.utils.session.lifecycle` também grava eventos `INFO` de início da tolerância,
reconexão e encerramento, independentemente de `LOG_TO_FILE`, para que decisões do monitor
permaneçam disponíveis no arquivo antes da saída do processo.
Os módulos consumidores obtêm seus loggers com `logging.getLogger(__name__)`; os diagnósticos de
sessão não possuem um gravador paralelo nem registram dados financeiros. Um filtro nos handlers da
aplicação aceita apenas os namespaces `app`, `run_app`, `core`, `services`, `views` e `__main__`.
No arquivo, avisos e erros dos namespaces `streamlit` e `tornado` também são aceitos, sempre
com mensagens e tracebacks substituídos por um diagnóstico contendo linha de origem e tipo
da exceção. Nível, horário e nome do logger são preservados. O handler de arquivo também é
conectado aos loggers desses namespaces já existentes que desativam propagação, como faz o
Streamlit; a configuração é reaplicada no início de cada execução de `app.py`.
Internals de outras dependências como `yfinance` e `peewee` não são copiados para `stdout` nem para o
arquivo, inclusive em `DEBUG`; falhas relevantes dessas integrações são convertidas pelos adapters
em eventos sanitizados da aplicação. Nomes de carteiras, tickers, quantidades, valores financeiros,
identificadores de sessão e conteúdo tabular não são registrados em nenhum nível. Caminhos absolutos
não são registrados em `INFO` ou níveis superiores. A única exceção em `DEBUG`, destinada ao
desenvolvimento com `APP_ENV=dev`, é o caminho do temporário cuja limpeza falhou e seu traceback;
o evento correspondente em `WARNING` não contém caminho. Em sistemas POSIX, o diretório de logs é
restrito a `0700`; o arquivo ativo e os backups rotacionados usam `0600` e têm essa permissão
reaplicada durante a rotação.

## Camadas e dependências

O repositório possui três camadas principais:

- **`core/`** contém a infraestrutura técnica e os contratos compartilhados. Inclui o `DatabaseManager`, os protocolos de `core/ports.py`, DAOs SQLite, constantes, textos localizados, formatação, gerenciamento de sessão, processamento da B3 e a integração de dados de mercado desacoplada da interface.
- **`services/`** contém as regras de aplicação e de domínio. Os serviços dependem de portas, e não do código de apresentação.
- **`views/`** contém a renderização e as interações do Streamlit. `StreamlitCachedMarketData` conecta a apresentação ao cache remoto não bloqueante; o catálogo e as projeções locais usam `st.cache_data`, com recuperação opcional das projeções em arquivo local.

A direção das dependências é `views` → `services` → contratos e adaptadores de `core`. A raiz de composição seleciona os adaptadores concretos. As views não devem conter cálculos de negócio, SQL direto ou regras de processamento das planilhas da B3.

### Serviços de domínio

As edições de Bazin passam por `SimulationService.save_bazin_configuration()`: o chamador
informa somente modelo, yield ou spread que deseja alterar. `PlanningConfigPort` expõe essa
operação e `PlanningDAO` atualiza apenas as colunas informadas, em uma única escrita SQLite.
Os demais parâmetros, a data inicial, o patrimônio manual zero e os indicadores de seleção
automática/manual permanecem intactos, mesmo quando a sessão tem valores antigos de outros
campos. Sem configuração existente, a operação não cria um planejamento. A edição inversa
continua em `save_planning_configuration()`, preservando os parâmetros de Bazin. Não há
alteração do schema ou das fórmulas de avaliação e aposentadoria.

- `AssetService` controla os lançamentos de transações e dividendos, importação B3, regularização de custos, histórico de operações paginado, lista de ativos monitorados, registros normalizados do catálogo e definição do dividend yield alvo do modelo de Bazin.
- `PortfolioReadService` concentra as leituras da carteira atrás de `PortfolioReadPort`: `read_portfolio()` fornece posições, resumo, holdings e composição por setor; `read_asset()` fornece posição, indicadores, extratos e proventos anuais; `read_history()` fornece evolução mensal e aportes; `read_planning()` fornece capital, base anterior ao plano e posições históricas para aposentadoria e metas. Os resultados nomeados estão em `core/portfolio_read.py`; as tabelas numéricas usam as colunas de `core/constants.py`. `services/_portfolio_projection.py` contém os cálculos internos sobre o mesmo ledger. Views não enriquecem posições nem calculam preço ajustado, YoC ou pesos. A composição liga cotações e `MarketAnalysisPort` ao módulo, sem depender da simulação; o card de capital combina o resumo com o resultado de `SimulationService` na apresentação.
- `SimulationService` controla as configurações de aposentadoria e os cálculos de anuidade antecipada. Os consumidores devem usar `get_current_simulation()` em vez de reimplementar o cálculo dos aportes. `prepare_historical_evolution()` combina o patrimônio inicial configurado com os aportes líquidos do período e prepara as curvas planejadas para os gráficos do Dashboard e do Planejamento, sem alterar os dados de origem nem o histórico de proventos recebidos. A série de aportes planejados acumula somente os aportes mensais, começando com um aporte no mês 0; os proventos planejados começam em zero e usam o patrimônio inicial mais os aportes anteriores como base a partir do mês 1.
- `PortfolioReadService.read_annual_dividends()` agrega diretamente os pagamentos do ledger por ano civil até hoje, do primeiro registro passado da carteira até o ano corrente, preenchendo anos sem pagamentos com zero. A leitura independe de posições atuais, cotações e custos conhecidos. `SimulationService.prepare_annual_dividend_comparison()` combina esses recebimentos com o planejado de cada ano, extraído da projeção acumulada existente, incluindo dezembro do ano corrente. As metas seguem a configuração atual; anos fora da projeção e planejamentos indisponíveis mantêm a meta ausente, sem substituir os recebimentos. Metas iguais a zero não geram divisão por zero no percentual atingido. Não há nova persistência ou cache.
- O preço ajustado e o YoC usam `position_dividends` e `position_l12m_dividends`, saldos de proventos atribuídos à posição remanescente pelo replay cronológico. Vendas reduzem esses saldos na proporção das cotas vendidas; a venda total os zera. Novas compras não recuperam proventos das cotas vendidas, e desdobramentos e grupamentos preservam os saldos. Proventos futuros não entram nos indicadores. Em datas iguais, operações precedem pagamentos, conforme a quantidade histórica diária. Os campos históricos `total_dividends`, `l12m_dividends` e `ytd_dividends` mantêm os recebimentos integrais para extratos e totais. Essa regra também se aplica ao YoC consolidado, sem alterar o SQLite.
- `GoalService`, em `services/goals_service.py`, controla as metas gerais da carteira, incluindo o reinvestimento opcional de dividendos e o progresso dos aportes anuais. Ele consome os valores planejados de `SimulationService` por meio de `PlanningProviderPort`, sem duplicar os cálculos de aposentadoria.
- `ShareQuantityGoalService`, em `services/share_quantity_goal_service.py`, controla a meta anual de quantidade de cotas por ticker. A base é a quantidade mantida em 1º de janeiro do ano corrente; o progresso mede as aquisições desde essa data, inclusive as que ainda têm custo pendente, excluindo entradas de custódia e ações corporativas. O serviço salva metas de cotas independentes da renda planejada, converte crescimento percentual em cotas com arredondamento para cima e mantém a base de 1º de janeiro durante o ano. Alvos ajustados por eventos corporativos também são arredondados para cima para cotas inteiras, preservando os ajustes contínuos da base e das aquisições e evitando criar uma cota extra por imprecisão numérica. Calcula o esforço anual por `máximo(alvo − base de 01/01, 0) × cotação atual` e a participação de cada ativo nesse esforço. Calcula separadamente o valor restante por `máximo(alvo − posição atual, 0) × cotação atual`; compras realizadas não diminuem o esforço anual. O aporte externo anual é o esforço total menos os proventos anuais projetados para a posição-alvo, com mínimo de zero, sem considerar vendas planejadas como recursos. Os proventos projetados são a soma de `alvo × média anual por cota`, pressupondo a posição-alvo durante um ano e seu reinvestimento no cálculo do aporte. O alerta compara esse aporte externo estimado com o aporte mensal corrigido de `get_current_simulation()` multiplicado por 12. Os indicadores usam tooltips para explicar as fórmulas e a origem dos valores; indisponibilidade de dados de mercado não impede salvar. Metas de manutenção (0%) e redução (até −100%, zero cotas) são permitidas. O progresso das reduções acompanha as vendas; manutenção exige quantidade igual ao alvo. Metas de redução permanecem visíveis após a venda total; essa classificação usa a base de 01/01 do ano consultado e os ajustes por eventos corporativos, inclusive quando o alvo foi salvo em um ano anterior. O progresso pode superar 100%.
- `LocalBackupService`, em `services/local_backup_service.py`, cria um conjunto de backup local para as carteiras selecionadas, valida cada cópia, calcula os hashes, gera os metadados e publica o conjunto de forma atômica. Sua interface não depende de provedor de nuvem.
- `LocalRestoreService`, em `services/local_restore_service.py`, autentica e inspeciona pacotes locais, valida manifesto, hashes, SQLite, identidade e compatibilidade, e orquestra a publicação de uma carteira por vez sem expor credenciais à apresentação.
- `MarketAnalysisService` é o módulo profundo de análise de mercado. Sua interface pública retorna a análise final do ticker; internamente, ele combina o snapshot remoto independente da carteira com as correções anuais da carteira ativa e somente então aplica as regras de `ValuationService`.
- `ValuationService` contém as regras puras do dividend yield alvo e do preço-teto de Bazin; não possui dependências do Streamlit, do banco de dados ou dos dados de mercado.

### Portas e adaptadores

O contrato de planejamento está em `core/planning.py`. A apresentação envia um
`PlanningConfiguration` para `SimulationService.save_planning_configuration()`, que normaliza
datas e mantém os parâmetros de valuation já salvos. A consulta do capital anterior passa por
`get_prior_invested_capital()`, usando o mesmo `PortfolioProviderPort` injetado em `app.py`.
Não há consulta direta da tela a `AssetService` ou `PortfolioReadService`.

`get_current_simulation()` continua sendo a referência para o plano persistido e seus aportes.
`simulate_scenario(PlanningScenario)` executa o sandbox sem ler nem gravar configurações ou
carteira. Os dois casos de uso compartilham a implementação financeira e retornam
`SimulationResult`, com atributos nomeados e acesso pelas chaves existentes. A anuidade
antecipada (`type=1`) permanece; prazo encerrado ou taxa não positiva resulta em aporte zero.
Na projeção com taxa zero, o patrimônio mantém a base inicial sem produzir valores indefinidos.
`get_scenario_projection()` prepara os datasets acumulado e mensal a partir do resultado já
calculado. `ProjectionChartWidget.render_scenario()` renderiza esses datasets por uma interface
pública; somente `render()` acrescenta o histórico do plano salvo.

Os valores dos widgets e o cache de aporte do plano salvo permanecem na sessão. O sandbox não
sobrescreve esse cache. O planejamento continua reutilizando o ledger do adaptador
`StreamlitCachedPortfolioRepository`, com as mesmas chaves de carteira, geração e revisão e
invalidação após mutações. Os cálculos financeiros são refeitos com as entradas atuais;
não há novo cache de resultados financeiros, alteração de schema ou migração de dados.

`PlanningConfigPort.get_min_transaction_date()` retorna `None` quando não há transações.
Nesse caso, sem data de início explícita, `SimulationService` usa o dia atual a cada cálculo,
sem persistir uma data provisória. Com transações, usa a primeira data do histórico; uma data
escolhida pelo usuário tem prioridade. A simulação fornece `effective_planning_start_date`
para que o indicador de tempo exiba **Planejamento iniciado Hoje** quando o início é hoje.

O formulário manual `ManualEntryWidget`, em `views/components/manual_entry.py`, é compartilhado
por Operações e pelo detalhamento da carteira. O detalhamento fornece um ticker fixo; o formulário
não permite substituí-lo e encaminha os lançamentos às mesmas interfaces de `AssetService`.
`AssetAnnualGoalWidget`, em `views/components/asset_annual_goal.py`, consulta o plano anual filtrado
para o ticker exibido. `ShareQuantityGoalService.save_asset_goal()` converte o percentual pela base
de 01/01 e reutiliza a validação e a persistência do plano, salvando somente esse ticker na tabela
existente. Metas individuais salvas permanecem editáveis na aba Metas mesmo com o acompanhamento
geral desativado. Os lançamentos usam a revisão persistida da carteira para invalidar projeções;
lançamentos e alterações contextuais de metas descartam snapshots do editor antes do rerun.
Os campos de cotas e percentual no detalhamento ficam lado a lado e salvam automaticamente por
callback ao confirmar a edição, sem botão de salvar. Após cada tentativa, os dois campos são
recriados a partir da meta persistida; falhas mantêm a meta anterior e exibem o erro. Sem posição
em 01/01, o percentual fica desabilitado com uma explicação. Abrir o detalhamento não salva metas.
O estado dos controles é separado por carteira e ticker e descartado na troca de carteira.

O arquivo `core/ports.py` define as fronteiras para persistência da carteira, origens de backup, correções de proventos, snapshots remotos, análise final de mercado, acesso ao catálogo de ativos, configuração do planejamento, registro do esquema do banco, processamento das planilhas da B3 e comunicação entre serviços. Os adaptadores de produção são os DAOs SQLite, `SQLitePortfolioBackupSourceFactory`, `MarketData`, `StreamlitCachedMarketData` e `B3ExcelParserAdapter`. Nos testes, essas fronteiras são substituídas por bancos isolados, mocks ou adaptadores injetados.

## Persistência

`PortfolioDAO.load_ledger()` lê transações, proventos e revisão numa única transação SQLite,
preservando a ordem de data e identificador. A conexão nasce e é fechada no DAO;
`PortfolioReadRepositoryPort` entrega somente o snapshot. As quantidades nas datas de
recebimento e no fechamento anual são reconstruídas em memória, sem abrir conexões por linha.
Falhas na leitura autoritativa propagam para o consumidor; falhas no cache usam o DAO como
fallback. Não houve alteração de schema para o módulo de leitura.

`ApplicationPaths`, em `core/application_paths.py`, é o módulo profundo que separa os recursos
descartáveis do pacote dos dados graváveis. Sua interface resolve os recursos incluídos no pacote,
a raiz de dados, o diretório das carteiras, o catálogo somente leitura, os logs e os backups. Também
prepara os diretórios obrigatórios do layout gravável, inventaria apenas bancos SQLite válidos e
concentra a migração das carteiras antigas. A raiz de composição `app.py` conecta esses caminhos ao
`DatabaseManager`, ao catálogo e aos adaptadores; as views não calculam caminhos do sistema
operacional.

As raízes graváveis padrão são `%LOCALAPPDATA%\RendaPerene` no Windows e
`$XDG_DATA_HOME/RendaPerene` no Linux, com fallback para `~/.local/share/RendaPerene`. O executável
e seus recursos podem ser substituídos sem mover as carteiras. O caminho resolvido do catálogo
integra a chave do cache de leitura, evitando reutilizar uma entrada caso a configuração do caminho
mude durante a execução.

O backup manual é publicado em
`backups/local-backups/<data>_<hora>_<microssegundos>_UTC_rendaperene_<backup_id>.rpb`, sem incorporar
nomes de carteiras no caminho. O identificador mantém a unicidade; a restauração também aceita os
nomes UUID anteriores. A interface apresenta todas as carteiras válidas marcadas por padrão e permite
selecionar um subconjunto. A raiz de composição injeta `SQLitePortfolioBackupSourceFactory` em
`LocalBackupService`. A seleção fixa o nome exibido, o arquivo e sua geração; o adaptador prepara o
schema existente e fornece uma conexão dedicada pelo `DatabaseManager`.
Carteiras ainda não abertas nesta versão recebem as migrações já existentes antes da cópia,
garantindo que possuam um identificador estável.

O módulo usa a API de backup do SQLite para incluir páginas confirmadas do WAL sem produzir cópias
parciais. Depois de fechar cada arquivo, abre a cópia como SQLite imutável, sem criar sidecars
WAL/SHM, exige `PRAGMA integrity_check = ok`, calcula o SHA-256 e gera metadados internos com o nome
exibido, identificadores da carteira, instalação e backup, criação em UTC, versões da aplicação e
schema. Todas as conexões selecionadas e seus reader locks permanecem abertos até a publicação do
pacote, impedindo exclusão ou substituição de uma carteira depois de sua cópia.
Cada cópia possui prazo total de 60 segundos e divide a operação em lotes; tentativas bloqueadas usam
um `busy_timeout` curto para que o callback de progresso possa cancelar a operação dentro desse
limite. Em sistemas POSIX, os diretórios de staging e publicados usam modo `0700`, e os SQLite e
JSON nascem com modo `0600`; diretórios de backup existentes também são restringidos antes da nova
operação. O cancelamento é tratado como carteira em uso e remove todo o diretório temporário.
Carteiras diferentes podem representar instantes ligeiramente distintos, mas cada SQLite é
internamente consistente. O staging é cifrado como RPB v1 e publicado somente quando todas as
carteiras e o manifesto estão completos; falhas removem o staging e não publicam backups. As
migrações normais eventualmente aplicadas às carteiras selecionadas permanecem como
ocorreriam ao abri-las no aplicativo. Seleções removidas, substituídas, inválidas, bloqueadas ou com
identificadores duplicados impedem a publicação do conjunto completo.

Cada carteira mantém seu UUID estável na tabela `portfolio_metadata`, portanto a identidade
acompanha uma futura restauração e não depende do nome do arquivo. A instalação mantém outro UUID
em `.installation-id`, na raiz de dados graváveis, criado atomicamente na primeira solicitação de
backup. Os novos backups são publicados como pacotes RPB v1 criptografados, sem retenção automática
e sem envio a provedores externos. O RPB usa AES-256-GCM,
autentica o cabeçalho e o conteúdo e deriva a chave da senha com Argon2id. A chave de recuperação
`.key` fica fora do pacote e nunca é persistida pela aplicação. O download usa o mesmo nome-base do
`.rpb`, mas a associação segura depende do `backup_id` autenticado, não do nome dos arquivos.

`LocalRestoreService` recebe o conteúdo criptografado e uma senha ou chave apenas em memória. Cada
execução lista os `.rpb` regulares em `backups/local-backups/` por modificação local decrescente;
o conteúdo selecionado é lido pelo serviço somente ao validar ou restaurar, sem aceitar caminhos
externos ou links simbólicos. Na restauração, o hash é conferido novamente antes da publicação.
Pacotes enviados pelo navegador continuam disponíveis para restauração entre instalações. Cada
inspeção materializa o `.rpb` em um diretório privado temporário, autentica o envelope, confere seu
`backup_id` contra o manifesto e valida contagem, caminhos, metadados, SHA-256,
`PRAGMA integrity_check`, identidade e schema de cada carteira. O temporário descriptografado é
removido ao fim da operação; se a limpeza falhar, a interface avisa onde verificar e remover
manualmente os arquivos remanescentes, inclusive na prévia ou após um erro. Uma publicação já
concluída continua sendo informada como sucesso. A prévia
retorna somente metadados autenticados e um destino fixado pela identidade:
uma carteira já conhecida mantém seu arquivo local; uma identidade nova requer um nome local escolhido
pelo usuário e validado por `ApplicationPaths`. A validação recusa nomes vazios, inválidos ou ocupados,
inclusive por arquivos inválidos, auxiliares e marcadores de exclusão. Também verifica em bytes o
nome do banco e os nomes auxiliares gerados contra o limite do sistema de arquivos. A disponibilidade
é conferida
novamente antes da publicação sob os locks existentes, sem substituir outra carteira. Chamadores
sem nome explícito ainda podem usar o destino legado `portfolio_restored_<id>.db`. Pacotes com várias
carteiras são restaurados individualmente.

Na prévia, a interface converte a data UTC autenticada para a hora local quando representável;
datas nos limites de `datetime` permanecem em UTC se a conversão local exceder esse intervalo.
A interface apresenta o nome da carteira de destino usado na navegação, sem exibir identificadores
de instalação, schema ou nomes de arquivos de carteiras ao usuário. A carteira selecionada já aparece
no seletor e não é repetida no resumo do destino; para uma identidade nova, o nome escolhido integra
a confirmação.

Schemas superiores a `CURRENT_SCHEMA_VERSION` são recusados; versões anteriores suportadas são
migradas em uma cópia temporária e verificadas novamente antes da publicação. A confirmação inclui
o hash do pacote, a identidade, a geração e uma assinatura do conteúdo lógico do SQLite; metadados
voláteis do WAL/SHM não invalidam a confirmação, mas alterações reais de conteúdo a cancelam. Para
um destino novo, a ocupação do nome e seus arquivos auxiliares também é reconferida sob lock. A
interface compara ainda a data UTC autenticada do backup com a modificação mais recente do banco ou
WAL e mostra um alerta informativo
quando o backup parece mais antigo. Datas nunca autorizam nem bloqueiam a restauração, porque os
relógios de dispositivos podem divergir.

A publicação final fica em `ApplicationPaths`: o lock de gerenciamento serializa mudanças de
inventário e o lock exclusivo da carteira aguarda todas as conexões leitoras. Em uma substituição,
o banco, WAL, SHM e geração anteriores são movidos para uma pasta UUID em
`backups/pre-restore/`; o SQLite preparado é publicado com `os.replace`, recebe uma nova geração e
invalida os caches locais de validação. Falhas restauram os arquivos anteriores. Se o próprio
rollback falhar, a cópia recuperável permanece, um tombstone impede a recriação silenciosa do banco
e a interface informa o caminho para recuperação manual. A sessão executora ativa a carteira
restaurada e limpa seu estado derivado; outras sessões detectam a nova geração antes do próximo
acesso.

O catálogo é o `assets.csv` incluído no pacote e nunca faz parte do armazenamento gravável. A
aplicação lê esse recurso diretamente, sem copiar, migrar ou mesclar catálogos de versões
anteriores. Dessa forma, uma nova versão substitui integralmente a referência distribuída. Tickers
presentes na carteira, mas ausentes do catálogo, permanecem no SQLite e recebem metadados neutros
somente para apresentação; esses metadados não constituem uma entrada de catálogo.

Quando existem bancos `.db` na antiga pasta `database/` ao lado da aplicação ou em pastas irmãs de
releases anteriores chamadas `RendaPerene-v*`, a barra lateral oferece sua importação. Se
mais de uma versão contém o mesmo nome de carteira, a versão válida mais recente prevalece; uma
cópia inválida mais nova não oculta uma cópia válida anterior. A migração valida a origem, copia
(sem mover) um backup para `backups/legacy-import/`, valida novamente a cópia temporária e somente
então publica o banco em
`database/`. A operação é idempotente e recusa qualquer sobrescrita quando há conteúdo diferente.
Bancos conflitantes podem ser publicados com outro nome seguro dentro de `database/`; a interface
sugere um nome livre, permite editá-lo e preserva tanto o banco existente quanto a origem antiga.
O marcador de conclusão registra o nome efetivamente publicado, continua aceitando o formato
legado sem destino explícito e faz a origem voltar a ser oferecida se essa publicação desaparecer
ou for recriada apenas com valores padrão. A detecção de uma carteira sem dados aceita tanto o
esquema atual quanto o esquema legado anterior às tabelas de preferências, metas e registros B3,
evitando tratar uma simples atualização de esquema como perda de conteúdo.
Bancos importados não são oferecidos novamente quando uma migração de esquema altera os bytes do
destino: a cópia imutável em `backups/legacy-import/` identifica a origem já processada.
Origens antigas que o usuário decide não importar recebem um marcador local separado, gravado
atomicamente em `backups/legacy-import/` com o digest lógico do SQLite. O marcador não altera nem
remove a origem, deixa de valer se seu conteúdo mudar e pode ser removido pela interface para voltar
a oferecer a carteira. Uma importação posterior elimina a preferência obsoleta. Importações e
alterações de preferência são serializadas por origem antiga antes de qualquer lock da carteira de
destino; assim, sessões concorrentes convergem para uma única publicação e um único marcador de
conclusão.
Bancos principais inicializados automaticamente apenas com os valores padrão podem ser substituídos
durante a importação; qualquer dado ou configuração do usuário torna o destino não substituível. A
cópia recuperável relevante permanece em `backups/legacy-import/`. Ao publicar uma carteira
importada, a raiz de composição invalida o estado da sessão derivado do banco e reinicia a execução
para carregar as configurações persistidas antes que a interface permita novas edições. Conexões
abertas pelo `DatabaseManager` registram leitores concorrentes; a publicação final aguarda esses
leitores sob o lock por carteira, impedindo que uma conexão SQLite aberta continue apontando para o
arquivo antigo durante uma substituição. Os locks usam bloqueios advisory do sistema operacional
mantidos por descritores abertos; por isso, um processo encerrado libera automaticamente sua posse
sem que outro processo precise apagar um arquivo de lock que pode já ter sido reutilizado. As
escritas continuam usando o bloqueio nativo do SQLite. A abertura e a inicialização do arquivo de
lock também podem sofrer contenção no Windows: nesses casos, o descritor incompleto é fechado e a
tentativa é repetida dentro do limite de espera existente, sem remover nem assumir o lock de outra
sessão. Erros de entrada/saída que não indicam contenção continuam sendo propagados.
Bancos inválidos não ficam disponíveis para seleção. Se a carteira ativa desaparecer ou se tornar
inválida, a seleção automática de uma alternativa também invalida o estado derivado da carteira
anterior antes de reiniciar a interface. Quando não existe alternativa válida, a aplicação usa um
novo nome `portfolio_recovery*.db`, preservando o arquivo inválido. O reset da carteira também
remove chaves de widgets de metas vinculadas ao banco anterior. Nomes de arquivos de carteiras e
dados financeiros não são escritos em logs.

A exclusão iniciada pela barra lateral também permanece encapsulada em `ApplicationPaths`. A
operação exige o nome completo do arquivo, aceita somente um banco SQLite válido dentro de
`database/`, permite selecionar uma carteira diferente da ativa e impede a remoção da última
carteira válida. Um lock de gerenciamento serializa
exclusões concorrentes e o lock exclusivo existente da carteira aguarda conexões leitoras antes da
movimentação. O banco, WAL, SHM e marcador de geração existentes são
movidos para uma pasta exclusiva em `backups/deleted-portfolios/`, com rollback em caso de falha.
Um tombstone oculto permanece em `database/` para que sessões obsoletas recusem a conexão em vez
de recriar silenciosamente um SQLite vazio. A criação explícita de uma carteira publica uma nova
geração sob o lock da carteira antes de remover esse marcador. Toda conexão compara essa geração
com a identidade guardada na sessão Streamlit; se o mesmo nome agora apontar para outra carteira,
o estado derivado é invalidado e a execução reinicia antes de qualquer acesso ao SQLite.
A confirmação de exclusão também é vinculada à geração da carteira selecionada e conferida
novamente sob o lock; se outra sessão substituir o mesmo nome, o texto anterior deixa de autorizar
a operação e o usuário precisa revisar e confirmar a nova carteira.
Esses backups são permanentes até a remoção manual. Quando a carteira ativa é excluída, a raiz de
composição escolhe outra carteira válida, invalida o estado derivado da sessão e reinicia a execução
antes de inicializar os adaptadores do novo banco.

A validação SQLite usa `PRAGMA quick_check` e mantém em memória o resultado pela identidade física,
caminho, tamanho e datas de modificação e alteração do banco e do WAL. O SHM é um índice
volátil atualizado também por leitores e não participa da chave do cache.
Reruns do Streamlit reutilizam a validação enquanto essa assinatura não muda; a comparação de
conteúdo lógico usada pelos marcadores de migração também é reutilizada para arquivos imutáveis.
Substituir o banco ou o WAL, mesmo preservando tamanho e data de modificação, produz uma nova
verificação.

O `DatabaseManager` descobre os provedores de esquema em `core/daos/` e solicita que cada DAO
registrado crie ou migre suas tabelas. Ao terminar, ele atualiza `PRAGMA user_version` para a versão
de schema conhecida pela aplicação sem rebaixar um valor futuro maior. Todas as tabelas ficam no
banco SQLite da carteira ativa. O
catálogo estático não é persistência do usuário: ele permanece no pacote, é acessado por uma porta
somente leitura e pode ser substituído por uma nova versão sem migração.

| Armazenamento | Finalidade |
| --- | --- |
| `transactions` | Registro das movimentações da carteira: `id`, `date`, `ticker`, `transaction_type`, `quantity`, `unit_price`, `fees`, `transaction_origin` e `cost_status` (`KNOWN`, `PENDING`, `CORRECTED`). `date` mantém a data manual nas operações conciliadas e recebe a data da planilha nas novas importações. `transaction_origin` identifica a origem do cadastro: operações manuais permanecem `MANUAL` após a conciliação; novas importações são `B3`. Os tipos persistidos são `BUY`, `SELL` e `GROUP`; entradas de custódia usam o efeito de quantidade de `BUY`, mas sua origem as exclui de aportes e metas de compras. |
| `b3_import_records` | Identidade SHA-256 dos campos normalizados da movimentação, registro original normalizado em JSON, natureza do evento, vínculo opcional à transação e decisão de importação. Transferências ignoradas e conciliações de grupos permanecem registradas sem uma transação agregada. |
| `b3_manual_reconciliations` | Liga uma linha B3 a uma ou mais operações manuais preservadas individualmente. Cada operação manual só pode integrar uma conciliação. |
| `dividends` | Pagamentos confirmados, recebidos ou futuros: `id`, `date` (pagamento), `ticker`, `dividend_type`, `total_value`, os campos opcionais `quantity` e `unit_price` (`REAL`) e `dividend_origin` (`MANUAL` para novos cadastros manuais; `LEGACY` por padrão). Os tipos são `DIVIDEND`, `JCP` e `YIELD`. O dia local determina se o pagamento ainda está a receber. |
| `tracked_market_assets` | Tickers acompanhados manualmente. Os ativos em carteira são combinados com essa lista no monitor de mercado. |
| `dividend_corrections` | Ajustes de dividendos por ticker e por ano, identificados por `(ticker, year)`. |
| `planning_configuration` | Configuração única (`id = 1`): data de nascimento, idade de aposentadoria, dados de renda, taxa de juros anual, salário mínimo, patrimônio inicial, modalidade de renda, parâmetros do modelo de Bazin e data opcional de início do planejamento. |
| `asset_accumulation_goals` | Uma meta de quantidade por ticker: base anual persistida, quantidade-alvo não negativa e modalidade, percentual-alvo opcional, peso derivado legado para o Dashboard, estado ativo, média de proventos de cinco anos e data de criação. A aplicação atualiza a base efetiva para 1º de janeiro no carregamento, sem depender de salvar novamente a cada virada de ano. |
| `goal_settings` | Preferências únicas da carteira para reinvestimento de dividendos e metas de quantidade de ações. O reinvestimento é ativado por padrão; as metas por ação permanecem desativadas até serem habilitadas. |
| `portfolio_metadata` | Identificador UUID estável da carteira, independente do nome do arquivo e preservado dentro de cada backup. Não contém nome da carteira nem dados financeiros. |
| `assets.csv` (recurso do pacote) | Catálogo versionado e somente leitura com metadados descritivos de tickers conhecidos. Tickers da carteira ausentes desse recurso permanecem válidos e não o alteram. |

O SQLite não declara chaves estrangeiras entre esses armazenamentos. Os serviços preservam programaticamente a consistência necessária.

A versão 2 do esquema permite metas de cotas iguais ou inferiores à base anual, inclusive zero. A migração automática substitui a restrição antiga e preserva os registros existentes. A versão 3 converte uma única vez as metas legadas por proventos ou percentual em quantidade fixa, usando o alvo já salvo e removendo o percentual persistido. Preserva a base, os pesos, a média de proventos, o estado ativo e a data de criação, usada como referência para os ajustes por eventos corporativos. Planejamento e Dashboard passam a usar o mesmo alvo independente da renda planejada; o crescimento exibido continua derivado da base de 01/01.

## Regras financeiras e de importação

A versão 4 adiciona `dividends.quantity` e `dividends.unit_price` como campos opcionais, sem
preencher estimativas no banco nem alterar os totais existentes. A migração é idempotente.
O mecanismo de backup e restauração usa essa versão para migrar backups antigos e rejeitar
esquemas futuros. Alterações de metadados dos proventos avançam a revisão das projeções locais.

A versão 7 adiciona `dividends.dividend_origin`, com padrão `LEGACY`, sem inferir a origem
dos pagamentos anteriores ou modificar seus valores. Novos pagamentos cadastrados por
`AssetService.add_dividend()` recebem `MANUAL`; completar metadados de um pagamento existente
não altera sua origem. Pagamentos de integrações continuam identificados pelos vínculos em
`b3_import_records`. A migração é idempotente e participa da migração de backups antigos.

`AssetService.get_movement_for_edit()` retorna um rascunho com os valores, a revisão local e a
permissão de edição; `update_movement()` valida e grava a correção. A implementação interna
`core/daos/movement_editing.py`, usada por `PortfolioDAO` e exposta por `PortfolioPort`,
revalida revisão, origem, vínculos e duplicatas sob `BEGIN IMMEDIATE`. Somente operações
`MANUAL` sem vínculos diretos ou em `b3_manual_reconciliations`, e pagamentos `MANUAL` sem
vínculos de integração, aceitam edição completa. Registros antigos sem origem comprovável
permanecem bloqueados. Os IDs e a origem são preservados; operações e proventos mantêm suas
respectivas categorias de registro. Os gatilhos existentes avançam a revisão e invalidam as
leituras em cache. Um salvamento sem alteração não avança a revisão.

`MovementEditorWidget` apresenta a própria tabela do histórico, usando os arquivos locais
`movement_table.js` e `movement_table.css` com `st.components.v2`. Células editáveis mostram
um lápis; a linha oferece salvar e cancelar. Campos derivados e registros protegidos não
oferecem edição. A página carrega valores originais, permissões e revisões na mesma leitura
SQLite, reutilizando os vínculos de proventos para as 25 linhas. O snapshot original do
rascunho fica em Python; os campos digitados permanecem no navegador até salvar ou cancelar.
Eventos identificam a instância e possuem sequência para impedir reprocessamento em reruns.
A instância pertence à carteira, geração, filtros e página; mudar esse contexto descarta a
edição. Salvar atualiza a aplicação inteira e invalida os rascunhos de metas. Conflitos ou
falhas preservam os campos digitados na linha, com opção de cancelar e reabrir.

A leitura do histórico e dos rascunhos de movimentações converte campos numéricos legados
armazenados como texto em PT-BR, aceitando espaços externos, vírgula decimal e ponto de
milhar. A normalização ocorre em memória no DAO; abrir a tela não regrava a carteira nem
avança sua revisão. `Formatter` e o editor recebem números. Valores inválidos ou ambíguos
geram uma mensagem de validação, sem substituir dados financeiros por zero.
Filtros de eventos e verificações de duplicatas usam a mesma normalização para manter
a classificação e as proteções ao editar registros antigos.

`render_manual_dividend_fields()` apresenta o cadastro manual com quantidade inteira positiva.
Ao escolher quantidade e valor unitário, `AssetService.get_current_share_quantity()` consulta
a posição até o dia atual por `PortfolioPort.get_quantity_on_date()`, independente da data
de pagamento digitada. A tela sugere esse valor ao iniciar o campo ou trocar o ativo, usando
estado já separado por carteira e geração. Reruns preservam a quantidade ajustada pelo usuário.
Ausência de posição mantém o campo vazio; falha na consulta permite preencher manualmente.
`AssetService.prepare_manual_dividend()`, também usada pela edição, rejeita quantidades
fracionárias digitadas manualmente, valida valores positivos e finitos, calcula totais com
arredondamento decimal de meio para cima em centavos e permite total explícito diferente do
produto. Pré-visualizações no navegador não substituem a validação e o cálculo ao salvar.
O editor preserva a precisão dos valores unitários, inclusive dízimas e notação científica;
apenas os totais calculados são arredondados em centavos, sem impor passo decimal ao unitário.
Quantidades fracionárias importadas e estimativas existentes são preservadas; nenhuma
quantidade estimada é gravada automaticamente como informada. Não há nova migração para
essa mudança de interface e validação.

As operações mantêm apenas `transactions.date`. Uma conciliação confirmada preserva a data,
o preço e as taxas dos lançamentos manuais; a data original da B3 fica no JSON de origem em
`b3_import_records.source_record`. Novas operações usam a data da planilha. O parser prioriza
`Data do Negócio`, quando disponível, e aceita `Data` ou `Data de Liquidação`. A classificação
da coluna serve somente à comparação durante a importação, sem criar outras datas no banco.
Ao importar uma planilha, `AssetService` sugere grupos de operações manuais compatíveis pelo ticker,
tipo, soma das quantidades, preço médio ponderado arredondado a três casas e valor da operação. As
operações de cada grupo devem ser da mesma data e estar no intervalo de dois a seis dias corridos
antes da liquidação, ou na mesma data quando só há data de negócio. Como a planilha não informa
taxas nem a corretora das operações manuais, elas não entram na comparação; a instituição da B3 é
exibida para orientar a decisão humana. `OperationsView` inicia cada sugestão sem seleção e exige
uma escolha explícita entre o lançamento existente e importar como nova operação. As escolhas
usam widgets fora de formulário para atualizar o botão a cada seleção; a confirmação fica
desabilitada até todas as sugestões terem uma escolha válida, sem reutilizar uma operação manual
em duas linhas B3. Ao escolher importar como nova, a operação B3 é importada separadamente.
O bloco de importação usa um fragmento Streamlit para que as seleções não executem novamente
as demais telas. A planilha lida e suas sugestões ficam somente na sessão atual, identificadas
pelo conteúdo do arquivo, carteira ativa, geração do banco e revisão das movimentações. Alterar
uma escolha reutiliza essa preparação; trocar o arquivo ou alterar a carteira renova as sugestões
e limpa as escolhas anteriores. A preparação é descartada após importar, retirar o arquivo,
trocar/restaurar a carteira ou ocorrer um erro. A confirmação continua revalidando os vínculos
no DAO antes de gravar, inclusive se outra sessão tiver alterado a conciliação.
O DAO revalida o grupo e grava os vínculos e
o registro de origem na mesma transação SQLite, sem criar ou apagar operações financeiras. As
reimportações mantêm a identidade B3 e não duplicam o efeito na carteira. O histórico de
movimentações continua mostrando apenas a data da operação.
`core/b3_reconciliation.py` concentra a política pura compartilhada pela sugestão e pela
confirmação: identidade do ativo/tipo, data única do grupo, intervalo de datas, quantidade,
preço médio ponderado e valor informado. As tolerâncias são de 0,0005 por cota (com margem
numérica de 1e-12) e, para o total, o maior entre 0,02 e `quantidade × 0,0005 + 0,01`.
A busca usa intervalos conservadores para selecionar subconjuntos e aplica essa mesma política
na decisão final. `PortfolioDAO` relê as operações e seus vínculos sob `BEGIN IMMEDIATE`
antes de confirmar; alterações incompatíveis, remoções e vínculos concorrentes são rejeitados.
`B3ImportContext` prepara a multiplicidade do lote e os IDs manuais confirmados, e cria
`B3ImportRequest` para cada registro sem acrescentar campos ocultos ao registro normalizado.
A multiplicidade descreve somente a exportação atual; não decide a identidade entre
exportações parciais. O contexto acompanha operações B3 já consumidas pelo lote e só incorpora
reconciliações após o commit; ele não é persistido nem compartilhado entre importações.
`PortfolioPort.import_b3_transaction(request, context)` não exige um callback de custódia.
Cada registro conserva sua própria transação: uma falha posterior não desfaz linhas já gravadas.
Não há alteração de schema, migração ou cache de resultados financeiros nessa refatoração.
A busca divide os lançamentos de cada data em duas metades e combina subconjuntos por quantidade
e intervalo de valor, exibindo até 25 grupos válidos. Cada metade admite até 65.536 subconjuntos
e visitas a estados parciais,
e a validação admite até 65.536 pares por linha B3. Se algum limite for atingido, a busca gera
um erro explícito na etapa de sugestões, antes de importar qualquer linha da planilha. Uma busca
incompleta nunca é tratada como ausência de correspondência.
A preparação compara também as linhas que disputam os mesmos lançamentos manuais. Se houver
uma combinação válida para todas essas linhas sem reutilizar lançamentos, um grupo dessa
combinação é preservado no início das opções de cada linha, mesmo quando ficaria fora das
primeiras 25 sugestões independentes. Nenhuma opção é selecionada automaticamente. A busca
conjunta é feita uma vez por preparação e tem um orçamento de 524.288 passos; atingir esse
limite interrompe a importação explicitamente, em vez de descartar silenciosamente combinações.
A versão 6 cria `b3_manual_reconciliations` para associar uma linha agregada da B3 a várias
operações manuais sem fundir seus registros.
O vínculo registra a confirmação com a B3 sem mudar `transaction_origin='MANUAL'`.
Na inicialização, operações marcadas anteriormente como `B3` que possuem esse vínculo comprovado
com uma negociação conciliada voltam a `MANUAL`. Essa correção é idempotente e preserva os valores,
datas e registros de importação; operações importadas sem vínculo manual mantêm sua origem `B3`.

O importador da B3 recebe a planilha selecionada pelo usuário, normaliza suas colunas e datas e produz registros internos de transações e dividendos em inglês.

- Compras atualizam o preço médio ponderado, incluindo as taxas.
- Vendas reduzem a quantidade mantida sem alterar o preço médio da posição restante.
- `PortfolioReadService` centraliza a regra dos aportes líquidos do histórico mensal e do acumulado YTD:
  compras mais taxas de compra menos vendas mais taxas de venda. O cálculo usa as transações
  fornecidas por `PortfolioReadRepositoryPort`, exclui custódia e preserva a indisponibilidade quando há custos
  pendentes de negociação no período selecionado. `GoalService` usa esse acumulado sem limitar
  retiradas líquidas a zero; valores negativos aumentam o restante da meta anual.
- Desdobramentos e bonificações da B3 são armazenados como transações `BUY` com custo zero.
- Grupamentos são armazenados como transações `GROUP`, que substituem a quantidade atual pela quantidade informada.
- Resgates são armazenados como transações `SELL`.
- Movimentos de direitos de subscrição, inclusive direitos não exercidos, são ignorados:
  não representam aquisição das ações e não geram posição nem custo pendente.
  A subscrição efetiva continua sendo importada como compra.
- Movimentos de dividendos, JCP e rendimentos cuja descrição indica transferência, como
  `Juros Sobre Capital Próprio - Transferido`, são descartados pelo parser antes da classificação
  financeira. Representam transferência do direito ao provento, sem recebimento ou alteração da
  quantidade de ações. Pagamentos normais mantêm o fluxo existente. Não há migração nem limpeza
  automática de recebimentos antigos, que não armazenam a descrição B3 para distingui-los com segurança.
- O parser distingue custódia, negociação e evento corporativo. Pares de `Transferência` com o mesmo ticker, data e quantidade, nas direções débito e crédito, representam troca de corretora e são marcados para serem ignorados. `Depósito` é uma aquisição recebida e é registrado como compra conhecida a custo zero. `Transferência - Liquidação` segue a direção de crédito ou débito como negociação; uma liquidação de crédito sem valor financeiro gera aquisição com custo pendente.
- Para entradas de custódia sem par, a política de `core/b3_reconciliation.py` avalia cronologicamente a quantidade com custo conhecido de dias anteriores; vendas reduzem essa cobertura proporcionalmente e grupamentos a ajustam. Custódia de saída é ignorada. Entradas com cobertura suficiente são ignoradas; as demais geram posição com custo pendente. O DAO consulta o histórico e aplica a política sob o mesmo bloqueio de escrita SQLite que registra a decisão.
- `PortfolioDAO` grava origem e efeito na posição atomicamente (`BEGIN IMMEDIATE`). A identidade de origem é independente do custo corrigido. A regularização valida valores finitos, positivos e taxas não negativas, atualiza apenas operações pendentes e preserva a origem; os cálculos são refeitos no próximo carregamento.
- Em **Custos pendentes da B3**, o botão vermelho **Ignorar** abre uma confirmação antes
  de desconsiderar a entrada. `AssetService.ignore_pending_cost()` delega ao DAO a remoção
  do efeito no ledger e a atualização da origem para `IGNORED`, com `transaction_id=NULL`,
  na mesma transação SQLite. A origem permanece para impedir a reimportação da mesma linha.
  A ação só aceita entradas B3 ainda pendentes, sem conciliação manual. A revisão da carteira
  é revalidada sob bloqueio; o popup também verifica a identidade da carteira ativa.
  Quantidades, histórico e indicadores são recalculados após a confirmação, com invalidação
  dos editores de metas. Não há alteração de schema nem migração.
- Operações manuais não são conciliadas automaticamente por igualdade exata. A importação sugere grupos de compras/vendas do mesmo ticker, tipo e data, cuja quantidade total e média ponderada arredondada a três casas correspondem à linha B3. O usuário escolhe se cada linha B3 corresponde ao grupo ou deve ser importada separadamente. Cada operação manual só pode integrar uma conciliação; a confirmação preserva datas, taxas e preços individuais e guarda a data B3 no registro de origem, sem adicionar evento financeiro duplicado. Dados financeiros pessoais continuam apenas no SQLite local e na sessão atual.
- A migração adiciona o status sem alterar custos antigos. Uma reimportação associa automaticamente apenas registros que já possuem origem B3 ou correções específicas reconhecidas pela assinatura completa do parser anterior; operações legadas sem proveniência permanecem separadas para não reclassificar silenciosamente uma compra manual. Quando a planilha não informa o custo de uma correção reconhecida, a operação existente é preservada e marcada como pendente. A regra atual de importação não atribui preços por ticker ou data. Decisões persistidas não são reclassificadas por importações posteriores de históricos mais antigos.
- Posições com custo pendente mantêm quantidade, valor de mercado e o capital investido de custo conhecido até então; preço médio e indicadores de rentabilidade dependentes do custo ficam indisponíveis. As telas exibem o capital conhecido junto de um aviso explícito de custos pendentes. A regularização fica em Ativos → Operações e invalida o cache da interface.
- Os cálculos dos aportes para aposentadoria usam pagamentos de anuidade antecipada (`type = 1`) por meio de `SimulationService.pmt_annuity_due()`. A soma do capital investido preserva somente custos conhecidos, inclusive a parcela conhecida de posições com aquisições pendentes; não estima os custos faltantes. Uma base inicial automática com custo pendente impede a simulação até a regularização.
- As projeções locais descartáveis do Dashboard e de Ativos usam uma revisão monotônica armazenada no SQLite. Gatilhos avançam a revisão após mudanças de transações, proventos, ativos acompanhados e correções anuais; a chave também inclui a geração publicada do arquivo, impedindo reutilização entre carteiras ou após restauração. Os caches remotos Yahoo e BCB não são limpos por essas mutações.
- `core/screen_cache.py` guarda apenas dados reconstruíveis em `cache/screens.db`, fora de `database/` e `backups/`. O arquivo tem esquema próprio versionado, payload JSON tipado com checksum e limites de 8 MiB por entrada e 128 MiB de payload total; nunca recebe operações ou credenciais como fonte autoritativa. Erro de leitura, gravação ou versão desconhecida desativa apenas aquele acesso ao cache. `StreamlitCachedPortfolioRepository` guarda snapshots descartáveis do ledger, separados das cotações, identificados por carteira, geração e revisão. A versão da chave foi alterada para ignorar as projeções anteriores. As consultas aplicam catálogo e filtros de data atuais depois do cache local e obtêm os dados de mercado novamente de suas interfaces públicas. Resultados enriquecidos não são persistidos, evitando composição desatualizada após resposta remota, troca de catálogo ou mudança de mês.

Na recuperação do ledger persistido em JSON, `StreamlitCachedPortfolioRepository` desabilita
a conversão automática de datas do pandas. As colunas `date` mantêm o texto ISO usado pelo
SQLite e pelos filtros e agrupamentos históricos, inclusive após reiniciar a aplicação.
A projeção histórica também aceita tabelas vazias cujas datas tenham tipo inferido numérico.

## Integrações externas

- O `yfinance` fornece cotações da B3, histórico de preços e dados de dividendos e valuation. Os tickers são consultados com o sufixo `.SA`. Quando a cotação atual está ausente, é zero ou não é finita, a integração utiliza o último fechamento diário positivo e finito antes de aplicar as regras de valuation.
- A integração calcula médias de proventos usando os anos disponíveis desde a listagem; anos listados sem pagamento contam como zero. Sem histórico utilizável, o planejamento mostra uma observação e não inventa uma meta de cotas.
- Os endpoints SGS do Banco Central do Brasil (BCB) fornecem valores de IPCA, Selic e salário mínimo. A integração desacoplada da interface utiliza valores alternativos quando uma requisição falha.
- O adaptador do Streamlit mantém cotações e snapshots remotos dos ativos em cache por 10 minutos, históricos de preço por uma hora e indicadores do BCB por 30 dias. O snapshot é identificado somente pelo ticker normalizado e pelo ano de referência; não contém carteira, sessão, correções locais nem parâmetros do modelo de Bazin. Ele inclui até dez anos completos do histórico anual de dividendos e dos fechamentos não ajustados necessários para a consulta Raio-X.
- `BackgroundMarketData`, em `core/background_market_data.py`, implementa as leituras remotas sobre
  `MarketDataCache`. A leitura retorna imediatamente uma cópia do último dado válido; cache vazio
  retorna indisponibilidade para ativos e referências provisórias para indicadores econômicos.
  `app.py` inicializa o recurso compartilhado por processo, mantido por `st.cache_resource`.
  `st.cache_data(refresh_mode="background")` não está disponível no Streamlit 1.58 instalado e,
  isoladamente, não garante leitura imediata de cache vazio.
- O cache remoto possui locks, limite de 512 entradas, fila de 128 atualizações e dois workers
  daemon. Chaves iguais compartilham a atualização; cotações são identificadas por ticker para
  reutilização entre listas diferentes. A medição de oito operações de I/O controladas de 50 ms
  levou aproximadamente 401 ms em série e 202 ms com dois workers; isso valida o agendamento,
  sem representar um benchmark de latência do Yahoo. Snapshots são agendados juntos antes de
  preparar o detalhamento. Workers consultam a fonte remota e gravam somente respostas válidas
  no arquivo de cache; não acessam o SQLite da carteira, `st.session_state` ou comandos de apresentação.
- Expiração e atualização manual preservam o dado anterior. Respostas inválidas ou falhas não
  substituem valores válidos; o fragmento agenda automaticamente uma nova tentativa após o
  backoff de 30 segundos para entradas ainda acompanhadas pela sessão. Uma revisão por entrada
  descarta respostas anteriores à atualização manual. A capacidade limitada pode remover
  entradas antigas; elas voltarão a ser carregadas em background quando solicitadas. O cache é
  descartável. Na abertura, entradas remotas válidas no arquivo local são recuperadas; entradas
  vencidas continuam legíveis com sua idade e são atualizadas em segundo plano. A atualização
  manual marca também a cópia persistida como vencida.
- `core/market_data_observer.py` concentra a observação por sessão: início de execução,
  registro de pedidos, revisões, polling, retry e reset. `BackgroundMarketData.observed()`
  compartilha a fonte e o cache existentes e registra a identidade normalizada antes de cada
  leitura, somente na thread leitora. A apresentação não reconstrói chaves do cache. Revisões
  concluídas entre leitura e polling são preservadas até provocarem a atualização da página.
  Cada execução renova os pedidos relevantes, mantendo a solicitação explícita de salário
  mínimo. Troca/restauração descarta o observador e ações pendentes, sem limpar o cache remoto.
- `views/market_data_status.py` renderiza os estados retornados pelo observador. Um fragmento
  verifica revisões a cada dois segundos e solicita rerun na thread Streamlit após uma resposta.
  A interface informa idade, atualização, referências provisórias e falhas. Sem todas as cotações,
  patrimônio total, rentabilidade e pesos mostram `N/D`; os gráficos de composição aguardam dados
  completos. Capital e proventos locais continuam disponíveis. A atualização manual do salário
  mínimo mantém o parâmetro atual e salva somente uma resposta válida do BCB na carteira solicitante.
  O observador associa a ação à carteira e à geração do arquivo; `PlanningView` consome a resposta
  antes dos widgets e salva pelo caso de uso existente. Edição manual, troca ou restauração
  cancela a ação; falha remota ou de gravação preserva o parâmetro anterior. O observador não
  executa comandos Streamlit nem acessa o SQLite da carteira.
- Em Ativos → Carteira, cada ticker possui uma aba nativa com estado: somente a aba ativa
  executa seu detalhamento, inclusive ao trocar de carteira ou alterar a lista de ativos.
  Em Carteira e no Raio-X, gráficos, históricos e indicadores são preparados
  automaticamente para o ticker selecionado. Os formulários de edição em Carteira ficam em
  expansores independentes, `Registrar movimentação` e `Meta anual deste ativo`, inicialmente
  recolhidos; cada formulário só é preparado quando seu expansor é aberto.
- Os indicadores remotos são consultados com validação estrita no background; consumidores
  headless mantêm os fallbacks anteriores. Cotações/snapshots/intraday usam TTL de 600 segundos,
  históricos de 3600 segundos e indicadores de 2592000 segundos. O modo de diagnóstico existente
  registra durações separadas `atualizacao.mercado.remote_*`, sem chaves nem dados financeiros,
  com `APP_ENV=dev` e `RENDA_PERENE_NAVIGATION_METRICS=true`.
- A cada análise, `MarketAnalysisService` relê do SQLite as correções anuais da carteira ativa fora do cache remoto, mescla-as aos históricos de cinco e dez anos e depois aplica `ValuationService`. Por isso, trocar de carteira ou salvar uma correção altera a chamada seguinte sem nova consulta ao Yahoo Finance e sem limpeza global do cache. Os eventos individuais de proventos continuam representando somente o histórico fornecido pelo Yahoo.
- O dividend yield histórico de cada ano utiliza o último preço de fechamento não ajustado daquele ano, e não a cotação atual.
- `UpdateChecker` consulta o endpoint público de latest release do GitHub uma vez por sessão, em uma thread de fundo. Ele compara somente versões semânticas, seleciona o asset pelo nome padronizado para Windows ou Ubuntu x64 e não acessa nem transmite dados locais. Falhas de rede, resposta e asset apenas geram logs seguros e não interrompem a interface.

Essas integrações permitem o uso local, mas precisam de acesso à rede quando dados atualizados são solicitados. A aplicação não realiza scraping do portal da B3; o próprio usuário importa a planilha oficial da B3.

## Empacotamento

`RendaPerene.spec` é a definição comum do PyInstaller para os builds `onedir`. O entry point é
`run_app.py`, e o bundle contém `app.py`, `core/`, `views/`, `services/`, o catálogo base,
`version.txt` e os recursos/metadados dinâmicos de Streamlit e Plotly. Bancos SQLite, catálogos do
usuário, planilhas, logs e outros arquivos pessoais ou gerados não são adicionados ao bundle.

Os scripts `build_windows.ps1` e `build_linux.sh` são comandos nativos de empacotamento e
criam ambientes virtuais dedicados antes de instalar as dependências. Eles produzem o instalador
EXE Windows e o DEB Ubuntu versionados. No Windows, o Inno Setup 6 envolve o bundle fixo
`RendaPerene/RendaPerene.exe`, com identidade estável e instalação por usuário, sem exigir
administrador. O destino padrão é `%LOCALAPPDATA%\Programs\RendaPerene`; o usuário pode escolher
outra pasta, reutilizada nas atualizações. Os atalhos permanecem apontando ao mesmo executável.
`scripts/windows_compiler.ps1` localiza o Inno Setup pelo caminho explícito
`INNO_SETUP_COMPILER`, pelo `PATH`, pelo registro ou pelas pastas padrão de instalação por
usuário e por máquina, antes de iniciar o build. Build e testes nativos usam a mesma busca.
Um manifesto identifica os arquivos privados `_internal` instalados: somente arquivos obsoletos
desse manifesto são removidos após a extração bem-sucedida, sem excluir recursos antigos
antes da conclusão da instalação. Carteiras, configurações e backups permanecem fora da instalação.
Após a extração e a remoção dos arquivos obsoletos, o instalador remove recursivamente apenas
diretórios vazios de `_internal`, sem seguir junctions ou outros reparse points. Essa limpeza
também corrige diretórios `.dist-info` vazios deixados por atualizações anteriores: eles podem
ocultar os metadados válidos da biblioteca, fazendo o Streamlit falhar ao iniciar uma nova
renderização e deixando gráficos da tela anterior no navegador. Diretórios não vazios e
recursos atuais são preservados; uma instalação interrompida não executa essa limpeza.
Um runtime hook mantém um mutex global com hash do diretório de perfil do usuário
enquanto qualquer processo empacotado desse usuário está aberto: instalação e
desinstalação pedem seu fechamento, sem encerrar o processo à força.
Cada build valida os recursos do diretório final e
inicia o executável em um diretório de dados temporário para verificar que o servidor Streamlit
chega a responder. O workflow executa os builds em runners Windows e Ubuntu 22.04 separados; tags
de release são rejeitadas quando não correspondem a `version.txt`.

O workflow de distribuição também pode ser executado manualmente para validar os builds sem publicar
um release. Em tags semânticas válidas, ele reutiliza o quality gate, aguarda os dois pacotes nativos,
gera um checksum SHA-256 para cada arquivo e publica um GitHub Release com o `GITHUB_TOKEN` de escopo
mínimo. O job de publicação é o único que recebe permissão `contents: write`; bancos, planilhas,
logs e overlays de catálogo não entram nos artefatos.

`scripts/test_windows_installer.ps1` roda somente em CI descartável: instala uma versão anterior
sintética, atualiza sem informar novamente pasta ou tarefas, verifica atalhos, remoção de runtime
obsoleto, ausência de limpeza prematura em upgrade com falha, preservação de arquivos sintéticos e bloqueio com o aplicativo aberto, e inicia o
executável instalado.
Após cada atualização sintética, os testes de navegador executam o `.exe` instalado no
Edge headless com carteiras temporárias e verificam que o Dashboard não permanece nas
outras telas. Falhas preservam diagnósticos no workflow de distribuição.
O teste isolado `scripts/test_windows_runtime_cleanup.ps1` compila o código de limpeza real
em um instalador sintético sem registro de desinstalação ou atalhos. Ele verifica metadados
obsoletos e órfãos, diretórios não vazios e junctions, sem usar a instalação pessoal.

No Ubuntu, `scripts/build_deb.py` recebe o bundle validado e produz o pacote amd64
`rendaperene`, com instalação em `/opt/rendaperene`, comando `/usr/bin/rendaperene` e entrada
`/usr/share/applications/rendaperene.desktop`. O dpkg gerencia substituição e remoção dos arquivos
do programa; não há repositório APT. O pacote declara as dependências nativas e recomenda um cofre
Secret Service para o backup opcional. Hooks `preinst`/`prerm` recusam atualizar/remover enquanto
`/proc/*/exe` identifica um processo dessa instalação, sem matá-lo. O aplicativo é aberto pelo
usuário normal, nunca pelo instalador como root. `scripts/test_deb.sh` valida instalação de uma
versão anterior sintética, bloqueio com processo aberto, upgrade, remoção de arquivos obsoletos,
entrada de menu, execução e preservação de dados sintéticos, somente em CI descartável.

O aviso de atualização seleciona o EXE Windows ou DEB Ubuntu. Executáveis antigos que procuram
somente ZIP/TAR.GZ precisam da primeira migração manual pelo GitHub Releases.

## Apresentação

O código, seus identificadores, o SQL e os comentários técnicos estão em inglês. A documentação, os textos da interface, os rótulos dos gráficos, as mensagens de ajuda e as tabelas renderizadas estão em português brasileiro. Valores em BRL exibidos ao usuário utilizam `Formatter.format_currency()`.

- **Dashboard** apresenta o progresso dos aportes anuais, o resumo da carteira, os gráficos, as posições detalhadas e as 10 últimas movimentações, mesmo sem posições atuais.
- **Proventos por ano no Dashboard** aparece após a evolução patrimonial e permanece disponível sem posições atuais. `DashboardCharts` sobrepõe a barra verde recebida, estreita, à barra verde clara planejada, larga e ao fundo; ambas partem de zero. O cursor mostra recebido, planejado e percentual atingido em cada ano. A interface informa quando não há histórico ou projeção válida. A meta do ano corrente abrange o ano inteiro, enquanto o recebido vai até hoje.
- **Ativos** coordena três subtelas: detalhes da carteira, monitoramento de mercado e valuation de Bazin (incluindo a consulta Raio-X de todo o catálogo) e operações manuais/importadas da B3. Na tela Mercado, `MarketView` apenas controla a navegação secundária; `MarketMonitoringView` e `AssetDeepDiveView` renderizam uma aba cada.
- **Planejamento** possui as abas internas `Aposentadoria` e `Metas`. `PlanningView` controla os parâmetros e projeções da aposentadoria; `GoalsView` controla a seleção de metas. O usuário pode ativar independentemente o reinvestimento de dividendos e as metas de quantidade por ação. A tabela de metas aparece apenas quando habilitada; cotas e crescimento anual são editáveis e sincronizados, com salvamento automático das alterações válidas no SQLite. O editor é um fragmento Streamlit: cada edição recalcula os indicadores usando um snapshot da tela, sem executar novamente o restante da página nem consultar mercado, posições ou simulação. O serviço valida e persiste apenas os tickers alterados em um lote atômico por `AccumulationGoalPort.upsert_accumulation_goals()`; entrada inválida ou falha de gravação preserva o snapshot anterior e mostra erro. Uma execução completa da página renova o snapshot. A participação no esforço financeiro é informativa.
- **Metas no Dashboard** consolida o progresso das metas por ação em uma barra ponderada pelo esforço anual desde 01/01, recalculado ao carregar, sem depender dos pesos antigos persistidos. Metas concluídas mantêm sua participação; cotações incompletas levam a pesos iguais entre as metas de compra, com indicação na tela. O painel possui detalhes por ticker ao passar o cursor e em uma seção expansível. A barra usa azul até 100% e uma camada verde para o excedente.
- **Backup local**, na barra lateral, permite selecionar uma ou mais carteiras, com todas marcadas por padrão, solicitar senha e baixar opcionalmente uma chave de recuperação separada. A mesma seção lista os pacotes locais mais recentes primeiro, permite enviar um `.rpb` externo, valida por senha ou `.key`, apresenta seus metadados, permite escolher uma carteira e exige confirmação explícita antes da restauração.
- **`ChartThemeAdapter`** aplica aos gráficos do dashboard e do planejamento a paleta compartilhada do Plotly, tipografia, grade, legenda, margens, marcações monetárias e comportamento unificado ao passar o cursor. Também centraliza as cores de fundo e texto das movimentações para os temas claro e escuro. Cada componente de gráfico continua responsável por seus próprios dados e eixos específicos.

O histórico unificado usa `AssetService.get_portfolio_activity(limit=10)` no Dashboard e
`AssetService.get_activity_page()` em Ativos → Operações, com 25 registros por página.
A porta `PortfolioPort.get_activity_records()` é implementada
por uma consulta única de `PortfolioDAO`, com `UNION ALL` entre transações e proventos e os
metadados B3 associados. A consulta lê somente o banco ativo, limita os registros no SQLite e
ordena por data decrescente; empates apresentam transações antes de proventos e IDs decrescentes
em cada origem. O vínculo único entre registro B3 e transação evita linhas duplicadas.
O serviço interpreta custos pendentes, eventos societários, transferências de custódia e os
valores com taxas. Não altera os cálculos de aporte líquido, patrimônio ou metas.
`PortfolioPort.get_activity_page_records()` aplica filtros parametrizados por período inclusivo,
evento e ticker antes de `LIMIT/OFFSET`; a contagem e a página usam a mesma transação de leitura.
A página é ajustada ao intervalo disponível caso os resultados diminuam. A classificação pura
de eventos em `core/activity.py` é compartilhada pelo serviço e por uma função registrada na
conexão SQLite, preservando os mesmos rótulos ao filtrar e exibir, inclusive eventos societários.
`get_activity_tickers()` consulta os tickers distintos das duas origens, sem depender das posições
atuais ou carregar o histórico financeiro. O serviço valida os filtros e prepara valores e
estimativas de quantidade somente para a página retornada. Não há alteração de esquema.
`PortfolioActivityWidget` compartilha a apresentação e os estados vazio/erro entre as duas telas;
valores conhecidos usam `Formatter.format_currency()`. A tabela usa `height="content"` para
exibir todos os registros da página sem rolagem vertical interna.
Não há novo cache de atividades: cada
renderização consulta a carteira ativa, refletindo importações, regularizações e trocas de
carteira. O botão do Dashboard usa um callback de sessão para selecionar Ativos e solicitar
a aba Operações antes de instanciar os controles de navegação no rerun seguinte.
O histórico de Operações é um fragmento Streamlit: filtros e navegação não reexecutam os
formulários de lançamento/importação. Alterar filtros reinicia a página; trocar de carteira
ou restaurar outra geração no mesmo caminho reinicia também os filtros. Períodos invertidos
geram aviso; falhas de leitura geram erro sanitizado. A instrumentação de desenvolvimento
detalha `manual_entry` nas etapas
`manual_catalog`, `manual_ticker_options` e `manual_controls`, sem registrar dados financeiros.
O tempo de `manual_controls` inclui o processamento quando o formulário é enviado.

O lançamento manual de compra e venda usa controles reativos em um fragmento Streamlit
com verificação a cada dois segundos, preservando as demais áreas da página. O catálogo
é carregado fora do fragmento. `MarketDataPort.get_price_on_date()` consulta somente a
sessão escolhida no Yahoo, com `auto_adjust=False`, sem substituir dias sem cotação por
pregões vizinhos. O Yahoo ainda pode revisar o histórico por desdobramentos; a cotação
é uma referência editável, nunca comprovação do preço negociado. A consulta do dia atual
é identificada como potencialmente provisória.

`BackgroundMarketData` reutiliza os trabalhadores limitados do cache remoto com a chave
`("date_price", ticker, data ISO)`: TTL de dez minutos para hoje e 24 horas para datas
passadas. Ausência de cotação é cacheada; erros usam o recuo de tentativas existente.
Datas futuras e seleções vazias não consultam a rede. O adaptador de apresentação consulta
esse cache sem registrar a requisição no observador global: a chegada da resposta atualiza
somente o fragmento do lançamento. O estado dos controles é isolado por carteira, geração
do arquivo e contexto (operações ou detalhe do ativo); cada seleção de ativo/data/tipo
reinicia a sugestão. Edições manuais impedem a aplicação de respostas posteriores, e
respostas de seleções antigas não preenchem a seleção atual. O preço começa vazio,
e o registro exige um valor válido, automático ou manual. A gravação continua usando
`AssetService`, apenas mediante o botão de registro, sem alteração no esquema SQLite.
O formulário prepara os nomes do catálogo em uma única passagem por
`AssetService.get_asset_catalog_entries(catalog)`, preservando o primeiro nome de cada código
duplicado. As opções não fazem consultas pandas por ticker e exibem cada código uma vez.
No detalhamento de um ativo, o ticker já é fixo: o formulário não carrega o catálogo nem
constrói opções de outros ativos. Vendas, proventos e eventos societários continuam verificando
os tickers em carteira antes de permitir o lançamento.
A apresentação destaca toda a linha com fundos adaptados ao tema em um `Styler`: compra em verde, venda
em vermelho, dividendo em azul, JCP em lilás, rendimento em laranja e os demais em roxo, mantendo
os nomes dos eventos visíveis. `ChartThemeAdapter.activity_row_colors()` centraliza as paletas
e retorna as cores de fundo e texto por evento; a tabela apenas aplica o estilo a toda a linha.
`ChartThemeAdapter.is_dark_theme()` identifica o tema ativo do
cliente: o tema escuro usa fundos escuros com texto claro e o claro usa fundos suaves com texto
escuro. O parser da B3 preserva
quantidade e preço unitário positivos e finitos dos proventos; metadados ausentes ou inválidos
não descartam o recebimento. `AssetService`
prioriza a quantidade informada e, sem ela, calcula Total ÷ Unitário sem arredondamento prévio,
marcando a quantidade como estimada. O unitário prioriza o preço importado, depois o total
dividido pela quantidade informada e, por último, a posição histórica na data do pagamento,
mantendo a regra antiga de Proventos recebidos. A apresentação diferencia quantidades estimadas
e mostra — quando faltam dados; valores estimados não são persistidos.
`PortfolioReadService.read_asset()` soma os unitários dos recebimentos do ano selecionado
usando a mesma prioridade da tabela detalhada: preço informado,
total dividido pela quantidade informada e posição histórica como fallback legado.
As quantidades no fim do ano e no fim do ano anterior continuam sendo posições históricas.
`PortfolioDAO.insert_dividend()` usa uma transação com `BEGIN IMMEDIATE` para inserir ou preencher
somente metadados ausentes de um recebimento identificado por data, ticker, tipo e total.
Reimportações idênticas não duplicam registros. Dados já conhecidos não são sobrescritos;
divergências e múltiplas correspondências antigas impedem a complementação. O retorno indica
inserção ou complementação, refletida na contagem de proventos da mensagem de importação.

### Proventos confirmados e pagamentos futuros (#67)

`DividendProvider`, em `core/ports.py`, fornece eventos por ticker e data inicial. O adapter
`YahooDividendProvider`, conectado em `app.py`, consulta tickers normalizados com `.SA` e retorna
data-ex e valor por ação. Não infere tipo, data-com, quantidade remunerada, imposto ou pagamento.
Ausência de eventos retorna uma coleção vazia; falhas remotas propagam para a orquestração e
são apresentadas como indisponibilidade, sem produzir um recebimento de valor zero.

`AssetService` é dono dos casos de uso de consulta, revisão, confirmação e ajuste de datas.
`services/_dividend_sync.py` implementa internamente a seleção de eventos ainda não revisados,
sugere a quantidade histórica anterior à data-ex e exige confirmação de tipo, quantidade,
valor por ação e datas das parcelas. A consulta só lê a carteira; as views não calculam totais.
O total de cada nova parcela é quantidade × unitário, arredondado em centavos por `ROUND_HALF_UP`.
Para JCP, tanto o lançamento manual quanto a revisão Yahoo oferecem valor bruto com IRRF
editável (inicialmente 17,5%) ou valor já líquido sem desconto. `core/dividends.py` centraliza
o cálculo: arredonda o bruto em centavos, calcula e arredonda o imposto por parcela e subtrai
do bruto. `total_value` e `unit_price` recebem apenas valores líquidos (unitário líquido =
total líquido / quantidade no modo bruto). Bruto e alíquota existem somente no formulário;
não há novas colunas. Pagamentos existentes e importações B3 não recebem desconto automático.
Alterações nos dados da revisão invalidam a prévia antes da confirmação. Decisões Yahoo
legadas que contêm `unit_value` continuam legíveis; novas decisões guardam apenas sua
impressão digital para detectar mudanças, sem persistir o valor bruto original.
Associar um pagamento já cadastrado preserva os seus valores. A confirmação de todas as parcelas
é atômica; uma revisão obsoleta ou associação inválida provoca rollback.
`prepare_dividend_search()` captura o ledger, decisões e provedor na thread de apresentação;
a consulta em segundo plano usa apenas esse snapshot e o provedor remoto, sem acessar SQLite
ou o estado da sessão. A quantidade histórica usa a projeção existente sobre esse ledger.
Falhas por ticker só são apresentadas como indisponibilidade quando há posição positiva na
data atual. Ativos zerados continuam elegíveis para eventos com direito histórico, sem avisos
de indisponibilidade da fonte.
O resultado apresenta em `suggestions` apenas eventos ainda não revisados e sem possível
correspondência com pagamentos cadastrados. Confirmados ou ignorados são excluídos pela
identidade Yahoo. Pagamentos do mesmo ativo, ainda não vinculados a outro evento, com data
igual ou posterior à data-ex e unitário menor ou aproximadamente igual ao anunciado, suprimem
silenciosamente a sugestão. O filtro admite parcelas, valores líquidos e arredondamento a três
casas; metadados ausentes usam total/quantidade informada ou estimada. Trata-se de uma heurística
que pode ocultar eventos distintos; não registra uma decisão, não associa nem altera recibos.
Pagamentos sem essa correspondência permanecem disponíveis para associação explícita durante
a confirmação. O formulário de detecção aparece somente quando há eventos pendentes.
O botão de busca manual permanece disponível sem pendências, inclusive após uma busca vazia
ou uma falha da fonte.

Sem alterar o schema ou sua versão, `PortfolioDAO` reutiliza `b3_import_records` como registro
de origem de proventos: `event_kind='DIVIDEND'`, `transaction_id=NULL`, chaves nos namespaces
`yahoo-dividend:` e `b3-dividend:`, e decisões `DIVIDEND_CONFIRMED`, `DIVIDEND_IGNORED` ou
`DIVIDEND_B3`. O JSON Yahoo preserva ticker, data-ex, uma impressão SHA-256 do valor original e IDs das parcelas;
o registro B3 identifica os pagamentos associados e preserva a linha de origem, incluindo
instituição e ocorrência para distinguir créditos iguais. Essas linhas não participam dos joins de
transações nem das conciliações de negociações. Permanecem nos backups da carteira, dispensando
um arquivo auxiliar. O ID do evento Yahoo depende de ticker/data-ex, e não do valor corrigível:
uma nova consulta não duplica nem sobrescreve pagamentos, mesmo se o Yahoo mudar o valor.

`core/daos/dividend_sync.py` contém a implementação interna das escritas de proventos do DAO.
As decisões e pagamentos são gravados sob `BEGIN IMMEDIATE`; a revisão local também avança
quando apenas a decisão muda. A busca de correspondências B3 usa a mesma regra na prévia e
na confirmação sob bloqueio: até 7 dias corridos antes ou depois da data B3 e diferença no total
de até o maior entre R$ 0,02 e 5% do valor absoluto informado pela B3. A comparação de valores
usa `Decimal`, incluindo os limites sem erro de representação binária. Um pagamento manual ou
legado único com o mesmo ticker, data, tipo e total, sem conflito nos metadados conhecidos,
tem prioridade sobre candidatos aproximados e é reconhecido sem confirmação; metadados ausentes
podem ser completados. Pagamentos exatos ambíguos exigem revisão, inclusive quando várias linhas
do extrato têm o mesmo ticker, data, tipo e total e disputam o mesmo pagamento legado.
`AssetService` identifica essa disputa antes de importar qualquer linha e desabilita a associação
automática pela opção explícita `allow_automatic_match` de `PortfolioPort.find_b3_dividend_candidates()`.
O DAO inclui pagamentos exatos nessas sugestões e revalida escolhas explícitas sem aplicar o atalho
automático, preservando a coerência entre prévia e gravação e os vínculos exclusivos por pagamento.
O planejamento do lote também reserva os pagamentos exatos não disputados, retirando seus IDs das
sugestões aproximadas de outras linhas. As decisões automáticas conservam o snapshot esperado para
revalidação pelo DAO sob bloqueio; completar dados ausentes reutiliza o upsert existente, preservando
valores conhecidos e a contagem de mudanças financeiras. A mesma preparação é usada na prévia e
antes de importar operações; uma mudança na revisão local durante as leituras invalida o planejamento.
Esse planejamento é transitório, sem migração nem novo cache.
Dentro desses limites, a importação sugere parcelas Yahoo ainda não conciliadas do mesmo ticker,
inclusive quando o tipo confirmado difere do informado pela B3, e pagamentos manuais ou legados
do mesmo ticker/tipo com divergências, mesmo após a data prevista. Divergências em pagamentos
B3 da mesma data continuam sujeitas à compatibilidade da instituição. Divergências de quantidade
ou unitário conhecidos exigem revisão mesmo quando data e total coincidem.
O usuário escolhe associar ou importar separadamente. A associação
atualiza tipo, data e total pela B3, preservando metadados existentes quando a B3 não os informa.
Pagamentos já conciliados pela B3 continuam sujeitos ao filtro por tipo.
As escolhas são validadas antes de importar operações e os registros escolhidos são revalidados
sob bloqueio. Cada linha permanece atômica; reimportar a origem já confirmada não a duplica.
O contexto do lote distingue novos créditos importados na mesma execução de pagamentos
anteriores, evitando solicitar conciliação entre linhas legítimas do próprio extrato.

`PortfolioReadService` e `PortfolioProjection` consideram somente pagamentos com data menor
ou igual ao dia de referência para totais recebidos, séries históricas, YoC, preço ajustado e
reinvestimento. As tabelas mantêm os futuros com o sufixo `- a receber`. Ao chegar a data
informada, o registro passa automaticamente a recebido, por convenção explícita do usuário,
sem comprovar um crédito bancário. O ajuste de data altera somente `dividends.date` e preserva
quantidade e valor. O cache contém o ledger bruto; datas e totais são classificados novamente
em cada leitura, inclusive após a mudança de dia sem qualquer escrita no SQLite.

No Resumo Patrimonial, os proventos totais, dos últimos 365 dias (L12M) e do ano
são somados diretamente do ledger de recebimentos, incluindo ativos totalmente vendidos.
As três somas respeitam a data de referência e o início opcional do período. O resumo
preserva os recebimentos mesmo sem posições abertas; uma carteira sem recebimentos nem
posições continua sem resumo. Esses valores não são somados novamente ao valor de mercado
das posições. O YoC permanece baseado nos proventos atribuídos às cotas ainda em carteira
e fica indisponível quando não há custo investido para servir de base.

`DividendSyncWidget` aparece na área comum de `app.py`, acima da navegação, inclusive no Dashboard.
A busca inicial é automática, executada em segundo plano por um executor compartilhado com
dois workers, e apresenta os tickers com eventos pendentes fora do expander. Um fragmento
acompanha o término sem bloquear a navegação; resultados obsoletos são descartados.
`DividendSearchSession`, em `services/dividend_search_session.py`, pertence à sessão e concentra
identidade da carteira, geração, dia, ticker, revisão, memória de tentativas, cancelamento,
coleta, falhas e validade dos resultados e rascunhos. `poll()` inicia ou reutiliza uma tentativa
e coleta sua conclusão; a tela recebe resultado, indicação de execução e falha, sem conhecer
Futures ou a ordem entre busca e coleta. Tentativas são reutilizadas no contexto atual,
inclusive após falha; a interface não oferece busca manual. Nova tentativa ou
mudança de contexto descarta resultado e rascunho e tenta cancelar o trabalho anterior.
Se ele já estiver em execução, sua conclusão não volta à revisão. `SessionManager` invalida o
módulo e remove seus controles ao trocar ou restaurar uma carteira.

Ao confirmar ou ignorar um evento, `advance_review()` mantém o lote detectado e usa
`AssetService.refresh_dividend_review()` para reconciliá-lo com o ledger e as decisões locais,
sem consultar o provedor remoto. Eventos revisados saem da fila, pagamentos já associados
deixam de ser oferecidos nos demais eventos e a revisão passa a usar a revisão atual do banco.
O rascunho e os controles do evento anterior são descartados. Mudanças de carteira ou geração
continuam invalidando o lote inteiro; falhas de gravação preservam o evento para nova tentativa.

`app.py` conecta o executor compartilhado, a identificação da carteira e `AssetService` por
`DividendSearchSourcePort`; o relógio também é injetável. A preparação do snapshot continua na
thread de apresentação. Somente o callback com o snapshot é enviado ao executor, sem acesso
a SQLite ou Streamlit no worker. Os testes do ciclo usam Futures controlados, sem montar telas
ou aguardar tempo real; os testes de tela cobrem avisos, revisão e confirmação explícita.
Falhas são visíveis e preservam o uso offline. O formulário exige revisar antes de salvar e
oferece associação a pagamentos existentes. Logs registram apenas eventos sanitizados.
O formulário de ajuste de data é renderizado exclusivamente em **Ativos → Operações** por
`render_reschedule()`, com estado separado da detecção global de proventos.

### Decisão de desenho: transições dos editores de metas (#91)

Os editores da tabela de metas e do detalhamento compartilham o tratamento de erros de
validação e persistência, a remoção do erro após sucesso e o avanço da revisão que reconstrói
os controles após cada tentativa. Essas transições ficam em `GoalEditorState`, no módulo
`views/components/goal_editor_state.py`. Os chamadores passam a conhecer apenas o contexto
do editor e a operação de edição; deixam de repetir a seleção de exceções, a mensagem de
falha de persistência e a atualização das chaves de erro e revisão.

A tabela conserva seu snapshot e o marcador de atualização pendente: sucesso substitui o
snapshot pelo resultado salvo, enquanto falha conserva o anterior. O detalhamento reconstrói
os controles pela meta persistida. Essas diferenças permanecem nos respectivos widgets.
Uma edição bem-sucedida invalida os estados derivados do outro editor; movimentações
invalidam ambos. Troca de carteira e restauração continuam limpando esses estados por
`SessionManager`. A edição em fragmento não faz novas consultas de mercado, carteira ou
simulação por célula.

O módulo compartilhado coordena somente apresentação e estado de sessão. As chamadas de
validação, cálculo e persistência continuam explícitas nos widgets e pertencem a
`ShareQuantityGoalService`. Não há novo serviço, protocolo, esquema ou migração.

## Site público estático (#102)

`site/` contém exclusivamente as páginas públicas de apresentação, privacidade e termos,
CSS compartilhado e uma ilustração SVG com dados fictícios. Não depende do Streamlit,
dos serviços ou dos bancos da aplicação, não executa JavaScript nem recebe tokens OAuth.
Links relativos permitem a publicação no subdiretório do GitHub Pages ou em domínio próprio.
O aplicativo continua local; somente o backup Drive opcional envia carteiras autorizadas.

`.github/workflows/pages.yml` valida o site em pull requests e publica somente `site/`
após pushes na `main` ou execução manual nessa branch. O job de deploy usa o ambiente
`github-pages` e permissões de Pages/OIDC, sem credenciais pessoais. Os testes estáticos
em `tests/test_public_site.py` também rodam isoladamente no workflow, sem conftest do app.
Não há migração, novo protocolo ou alteração de cache/sessão. Domínio, HTTPS, contatos e
comprovação de propriedade OAuth estão em [Configuração do site](docs/github-pages-setup.md).
A política distingue a ausência de telemetria do aplicativo dos registros de hospedagem.

## Crescimento da renda em proventos no Dashboard

`PortfolioReadService.read_dividend_growth()` agrega o ledger local por ticker em duas janelas
consecutivas de meses inteiros: o mês atual e os 11 anteriores, comparados aos 12 meses anteriores
a esse período. Em dezembro, por exemplo, compara janeiro a dezembro com o ano anterior inteiro.
Inclui dividendos, JCP e rendimentos de ativos vendidos e pagamentos futuros já cadastrados
dentro do mês atual; exclui meses seguintes. Essa inclusão de futuros é exclusiva deste gráfico:
os demais totais recebidos, inclusive o histórico anual, continuam limitados à data de referência.
O resultado contém os totais, a participação no período atual e o crescimento individual e total.
Base anterior zero produz crescimento indisponível; recebimentos apenas no período anterior
produzem queda de 100% e participação zero. Sem recebimentos nas duas janelas, o resultado é vazio.

`DashboardCharts` exibe barras horizontais ao lado do histórico anual, com participação crescente
de cima para baixo, crescimento total abaixo do título e valores em reais no hover. Os cálculos
da renda não dependem de posições, cotações ou planejamento e incluem o efeito de compras e vendas.

O gráfico consulta apenas os recebimentos do ledger local, sem buscar histórico de mercado
para calcular crescimento ou participação. Não há novo cache, integração ou migração;
a classificação das datas é refeita em cada leitura.

## Validação

O Pytest usa o `pytest.ini` para disponibilizar a raiz do repositório durante as importações. A fixture compartilhada de testes redireciona a persistência para um banco isolado e configura os adaptadores de teste.

A descoberta padrão roda `tests/`. A suíte separada `e2e/`, executada explicitamente com
`pytest e2e`, usa Playwright/Chromium e inicia o Streamlit em subprocesso. O iniciador de
testes executa o `app.py` completo, redirecionando `ApplicationPaths.discover()` para
recursos copiados e armazenamento temporário, incluindo a origem de migração legada.
Serviços, DAOs, SQLite e caches permanecem reais; fontes de mercado, proventos e
atualizações usam respostas determinísticas. Requisições externas do navegador são
bloqueadas, e conexões externas via `socket.create_connection` no servidor são rejeitadas.
A jornada cria uma carteira, compra com taxas, vende parcialmente e verifica o preço médio
exibido e o ledger persistido após reiniciar o servidor e abrir uma nova sessão.
Não há mudança no schema ou no comportamento de produção. O CI executa essa suíte em um
job Chromium/Ubuntu e preserva logs, capturas e traces nas falhas; os comandos estão no
[guia de desenvolvimento](docs/development.md#testes-ponta-a-ponta-e2e).

`e2e/test_movement_editing.py` inicia uma tela isolada do histórico com SQLite temporário e
o componente real do Streamlit, sem fontes externas de dados. Verifica edição e cancelamento
na própria linha, quantidade inteira manual, preservação de frações importadas e conflitos
com gravações concorrentes. Os testes Python usam um adaptador do renderizador para validar
paginação, mensagens e eventos sem depender do navegador.

```bash
venv/bin/pytest
venv/bin/ruff check .
venv/bin/ruff format --check .
```

O Ruff usa Python 3.10 como versão-alvo, limita as linhas a 100 caracteres e exclui intencionalmente
`tests/`. A configuração inicial do CI ignora `PLR0913` apenas nas interfaces legadas de carteira e
planejamento acompanhadas pelas issues #23 e #24. O GitHub Actions executa lint e formatação no
Ubuntu e a suíte de testes no Ubuntu e no Windows, tanto em pull requests destinados à `main` quanto
em pushes para a `main`.
