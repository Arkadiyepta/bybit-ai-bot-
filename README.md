# Криптосканер

[Открыть сканер](https://arkadiyepta.github.io/bybit-ai-bot-/)

Для BTC, ETH, ZEC и SOL основная карточка собирает публичную сводку [CoinGlass](https://www.coinglass.com/currencies/BTC). Она показывает открытый интерес в USD и его суточное изменение, взвешенный по нему фандинг, объём фьючерсов и ликвидации за 24 часа. У каждой монеты есть время публикации в МСК и ссылка на модельную карту ликвидаций. При пропуске или смене формата источника недоступные значения обозначаются прочерком.

<a id="hourly-method"></a>

## Часовой прогноз по четырём монетам

[Журнал в сканере](https://arkadiyepta.github.io/bybit-ai-bot-/#hourly) · [Зафиксированные данные](https://github.com/Arkadiyepta/bybit-ai-bot-/blob/bingx-data/hourly.json) · [Изменения по времени](https://github.com/Arkadiyepta/bybit-ai-bot-/commits/bingx-data/hourly.json)

29 декабря 2026 года, 02:00–09:00 МСК. Семь часовых свечей по BTC, ETH, ZEC и SOL на бессрочных контрактах BingX к USDT. В 01:00 час уже начался, поэтому первый проверяемый интервал открывается в 02:00. На каждый час приходится до четырёх предварительных прогнозов. Расчёт выполняется на сервере, вкладку можно закрыть.

**Когда появляется прогноз.** Пусть проверяемая свеча начинается в момент T. В предыдущем часу алгоритм использует закрытые свечи по T−1 час включительно. Для прогноза на 02:00–03:00 берём закрытия по 01:00. Свеча между 01:00 и 02:00 на момент расчёта ещё формируется. Это закрытие задаёт лимит, а возможную цену исполнения проверяем отдельно по минутам. На запись отводится время до T минус 90 секунд. Если данных нет, программа пробует ещё раз в том же часу. Пропущенные прогнозы остаются пропусками.

**Проверка.** LONG верен, если закрытие целевой свечи выше её открытия. SHORT верен при закрытии ниже открытия. Равенство считается промахом. После закрытия выдерживаем минимум пять секунд по серверному времени. Сравниваем OHLC за час с открытием первой, закрытием четвёртой и экстремумами всех четырёх 15-минутных свечей того же контракта. При пропуске или расхождении ждём повторной проверки. Для всех цен используем [публичные свечи по сделкам BingX](https://github.com/BingX-API/api-ai-skills/blob/main/skills/swap-market/api-reference.md). Финансирование, комиссия, плечо и исполнение ордера в оценку направления не входят.

**Как меняется расчёт.** Для каждой монеты модель пересчитывает коэффициенты по последним 432 завершённым примерам. Входные данные каждого примера — 200 часовых свечей. Учитываются расхождение EMA 20 и EMA 50, RSI 14, тело последней свечи, динамика за 6 часов, объём к среднему за предыдущие сутки и выход из диапазона 16 часов. Тело, импульс и разница EMA нормируются по среднему истинному диапазону за 14 часов. При свипе цена должна выйти за уровень и закрыться обратно за ним. Касание или закрытие на уровне не засчитывается как пробой.

Используется линейная модель с L2-регуляризацией, коэффициент регуляризации 72. Цель принимает значения +1, 0 и −1. По знаку итогового значения выбирается направление. При точном нуле решают последовательно тело последней входной свечи, знак разницы EMA и, при равенстве, LONG. Вклад факторов показывает, как сформировался прогноз. Он не даёт вероятности выигрыша.

После закрытия каждого нового часа соответствующая фактическая метка включается в обучение для следующего доступного расчёта, а самая старая выбывает. Например, результат 02:00–03:00 впервые доступен для расчёта на 04:00–05:00. Он не может изменить уже записанный прогноз на 03:00–04:00. Отдельно в журнале сохраняются доступные на момент прогноза замеры CoinGlass, OI и фандинга BingX. Их влияние можно исследовать в дальнейшем, пока для них нет сопоставимой исторической выборки в этой модели.

**Два независимых счётчика.** Для исторической проверки расчёт повторяется на 336 последовательных часах каждой монеты с тем же отступом до целевого часа. При каждом шаге доступны только более ранние результаты. Первая таблица сравнения фиксирует срез на момент первого полного прогноза. У последующих прогнозов указывается свой срез. Общая точность за ночь учитывает только заранее опубликованные и проверенные записи. Сравнение с прежним EMA / RSI проводится на совпадающих часах с направлениями, часы WAIT вынесены отдельно. Ошибки разбиты по монете, направлению и совпадению со старым правилом. Малый размер выборки и зависимость движений монет ограничивают выводы.

**Публикация.** Существующий [процесс GitHub Actions](https://github.com/Arkadiyepta/bybit-ai-bot-/actions/workflows/bingx-ratios.yml) при каждом запуске проверяет, есть ли новые часы. В ветке `bingx-data` прогнозы записываются в `calls`, результаты отдельно в `results`. Ключ записи состоит из монеты и времени открытия в миллисекундах UTC. Метод и окно фиксированы. После 09:00 новых прогнозов для этой проверки нет. Остаётся возможной сверка задержавшихся данных. Для расчёта прогнозов ключи биржи не нужны.

Проверка кода выполняется командой `python3 -B -m unittest discover -s tests`. Для повторного запуска скачайте текущий журнал и выполните `python3 -B scripts/hourly.py previous.json next.json --market market.json`. Отсутствие свежей сводки не препятствует расчёту по ценам.

### Симуляция входа и выхода

Вкладка «План» показывает заранее записанные уровни в USDT. Вкладка «Вход и выход» показывает расчётные цены и минуты исполнения, причину выхода и процент после комиссий. «Свеча» оценивает только направление. Для ордеров реального счёта по этим данным нельзя установить ни исполнение, ни фактические расходы. Программа не размещает ордера.

- В журнале `plans` лимит равен последнему известному закрытию H1. Стоп отстоит от лимита на половину среднего истинного диапазона 14 часов, округлённую до шага цены. Цель отстоит на два таких шага риска в сторону прогноза. Уровни фиксируются до начала часа.
- Вход возможен в первые 15 минут. Если час открывается на стопе, цели или за ними, план отменяется. Для лонга требуется цена строго ниже лимита, для шорта — строго выше. Если минута открылась по более выгодной цене в границах, берём её. Простое касание не доказывает исполнение.
- После входа выход происходит по первому достигнутому уровню стопа или цели. При разрыве цены для открытой позиции используется цена открытия минуты. Если оба уровня не достигнуты, берём закрытие часа. Неясная последовательность цен в одной минуте записывается отдельно и не влияет на среднее. Для внутриминутных событий указываем минуту свечи, точное время сделки неизвестно.
- В `positions` промежуточный результат помечен `final=false`. После сверки всех 60 минут с часовым OHLC и проверки четырёх 15-минутных свечей выставляется `final=true`. Если минут не хватает, проверка продолжится при следующем запуске. Обновления поступают с задержкой.
- Результат считается от цены входа без плеча. Для лонга берём выход минус вход, для шорта — вход минус выход. Вычитаем 0,05% от входа и 0,05% от выхода, затем делим на вход. Это условная ставка для сравнения, включая лимитные заявки. Персональный тариф, проскальзывание, фандинг и ликвидации не моделируются.

### Как проверены правила входа

[Сводка по монетам и периодам](tests/paper-history.json) включает 768 часовых примеров с 01:00 21 декабря до 01:00 29 декабря 2026 года по Москве. Проверено 46 080 минутных свечей BingX. Это ретроспективный расчёт. Он не включён в ночную статистику. Для воспроизведения запустите `python3 -B scripts/check_paper_history.py`. Понадобится доступ к историческим свечам BingX.

| Способ | Расчётных позиций | В плюс | Среднее после комиссий |
|---|---:|---:|---:|
| На открытии до закрытия часа | 768 | 313 | −0,062% |
| Лимит в первые 15 минут | 379 | 116 | −0,137% |
| После закрытия пятиминутной свечи | 141 | 50 | −0,207% |

Третий способ требует касания уровня и закрытия одной из первых трёх пятиминутных свечей по направлению прогноза за ним. До подтверждения стоп и цель должны остаться нетронутыми. На открытии следующей минуты цена должна находиться между лимитом и серединой интервала от стопа до цели в направлении прогноза. В остальных случаях вход пропускается.

Средние относятся только к позициям с однозначным выходом, состав выборок различается. У лимитного правила было 190 выходов по стопу, 16 по цели, 173 по времени и 389 случаев без входа. Ни один из трёх способов не показал положительного среднего после расчётных комиссий. Это основание продолжать проверку без реальных сделок.

### Ликвидность и ошибки

После каждого закрытия в журнале `quality.reviews` отдельно отмечаются ошибка направления и убыток расчётной позиции с учётом комиссии. При неполной сверке решение откладывается. Без входа или при неоднозначной последовательности касаний финансового результата нет, а направление по-прежнему проверяется. Учитывается последняя закрытая свеча, доступная при публикации. Результат 02:00–03:00 впервые влияет на 04:00–05:00. На момент закрытия промежуточный план 03:00–04:00 уже записан.

При любом из двух отрицательных исходов для той же монеты на один следующий доступный час включается строгий отбор в отдельной симуляции. Если ошибки и убытка нет, используется обычный режим. Основные прогнозы и уровни остаются для честного сравнения. Проверка не открывает реальные позиции.

**Проверка стакана.** В `quality.checks` фиксируется первый допустимый снимок [BingX](https://github.com/BingX-API/api-ai-skills/blob/main/skills/swap-market/api-reference.md) после подготовки плана и до начала часа с запасом 90 секунд. Максимальный возраст снимка при записи — 60 секунд. Нельзя считать его состоянием стакана на момент входа. На каждой стороне складываем цену, умноженную на количество в базовом активе, в пределах 0,1% от середины спреда. Проверяем покрытие диапазона и порядок цен. Пропущенные снимки задним числом не создаются.

В строгом режиме достаточно любого из трёх условий для пропуска в дополнительной симуляции.

- Спред BingX превышает 10% расстояния от лимита до стопа.
- Объём заявок на одной стороне стакана составляет менее пятой части другой стороны либо равен нулю.
- Объём последней закрытой часовой свечи BingX ниже половины среднего за 24 предыдущих часа.

Это исследовательские пороги. Они не гарантируют более точного прогноза. У фильтра измеряем и пропущенные убытки, и пропущенные прибыли по исходным позициям. Сравниваем средний результат на одинаковое число проверенных планов. Пропуски фильтра и отсутствие входа дают ноль. Нет данных, неоднозначное исполнение или отсутствие сверки исключают пример из обеих выборок.

**Независимая проверка направления.** В `quality.alternatives` используется [Binance USD-M](https://github.com/binance/binance-public-data#futures) за те же закрытые часы. К исходным признакам добавлены доля оборота по инициативе покупателей, отношение оборота к среднему за 24 предыдущих часа и разница закрытий BingX и Binance. Источник дополняется только до открытия часа, после проверки воспроизводимости исходного прогноза. Пропуски одной площадки не заполняются данными другой. Сравнение точности идёт только по парам прогнозов, записанным до начала проверяемого часа.

[Проверка на истории](tests/flow-history.json) воспроизводится командой `python3 -B scripts/check_flow_history.py`. На 768 одинаковых часах базовая модель угадала направление 379 раз, расширенная — 371. Среднее после расчётных комиссий составило −0,137% и −0,130% соответственно на закрытую позицию. В последние сутки расширенный вариант показал −0,239% против −0,225% у исходного. Улучшение не подтверждено. Исторический стакан недоступен в этом наборе, поэтому эффективность самого фильтра оценивается только по снимкам, записанным заранее.

### Макрокалендарь и мировые новости

В разделе «Экономика и политика» выберите «К свече», чтобы увидеть публикации за выбранный час и предыдущие 12 часов. Отдельно доступны календарь, сообщения регуляторов, мировых СМИ и криптоновости. Все времена указаны по Москве. [Журнал событий](https://github.com/Arkadiyepta/bybit-ai-bot-/blob/bingx-data/events.json) охватывает ночную проверку 29 декабря 2026 года с 02:00 до 09:00. В календарь также входят выбранные события в пределах 72 часов после конца проверки.

- Календарь сверяется с [ФРС](https://www.federalreserve.gov/newsevents/calendar.htm), [BLS](https://www.bls.gov/schedule/), [BEA](https://www.bea.gov/news/schedule) и [Банком Японии](https://www.boj.or.jp/en/about/calendar/index.htm). Время в расписании само по себе не подтверждает выход данных. Если время изменилось, в журнале сохраняется прежняя запись.
- [Сборщик](scripts/events.py) проверяет официальные ленты, включая ЕЦБ и Банк России, а также новости ООН, BBC, CNBC, Financial Times и Al Jazeera. Фильтр по русским и английским ключевым словам может пропустить событие или включить нерелевантный заголовок. Вкладка «Крипто» использует свежую сводку по четырём монетам.
- Время публикации и момент первого обнаружения сканером (`firstSeen`) хранятся отдельно. Поздно найденная новость видна с соответствующей пометкой. Заголовки не изменяют зафиксированные прогнозы. Совпадение по времени не доказывает влияния новости на цену.
- GitHub Actions запускает сбор по расписанию раз в 15 минут, возможны задержки. Открытая вкладка проверяет обновления журнала раз в две минуты до конца наблюдения. В строке опроса указаны время и недоступные источники. История проверок хранится в `checks`.

## Открытые позиции

[CoinGlass](https://www.coinglass.com/legend/indicators/open-interest) считает пару сторон контракта один раз. В таблице каждая сторона равна величине открытого интереса. Суммировать столбцы нельзя. Показан номинал. Залог, размер плеча и число трейдеров по этому показателю определить нельзя.

[BingX](https://github.com/BingX-API/api-ai-skills/blob/main/skills/swap-market/api-reference.md) отдаёт номинал по каждому из четырёх контрактов в USDT. Пока вкладка открыта, браузер запрашивает его для выбранной монеты раз в минуту. Если прямой запрос недоступен, показывается замер из последней выгрузки с его временем. Binance публикует доли счетов по всему контракту и отдельно распределение объёма позиций верхних 20% трейдеров по балансу маржи. Эти проценты применимы только к своей выборке.

## Как обновляются данные

GitHub Actions запрашивает сводку каждые 15 минут. Срок запуска зависит от очереди GitHub. Браузер сверяет [сводку](https://github.com/Arkadiyepta/bybit-ai-bot-/tree/bingx-data) каждые 5 минут и отмечает устаревшие данные. В таблице сравнения показаны закрытия одной завершённой 15-минутной свечи бессрочных контрактов на BingX, Binance и Bybit. По BingX также выводятся последний рассчитанный фандинг, диапазон предыдущих 16 свечей и локальные экстремумы с двумя соседними свечами с каждой стороны. Пробой определяется по закрытию за уровнем. Свип требует возврата обратно за уровень на закрытии той же свечи. Для ретеста нужна отдельная проверка.

Заголовки за 48 часов отбираются по названию монеты и тикеру из доступных лент CoinDesk, Cointelegraph, публичных объявлений Binance в Telegram и релизов проектов на GitHub. Поиск в X доступен по ссылке. Недоступные каналы пропускаются.

## Сигналы и история

В режиме «Авто» сканер получает тикеры и свечи с BingX. При недоступности используются данные Binance. Выбор биржи вручную фиксирует источник. Bybit доступна для сравнения и ручного выбора. Сканер рассчитывает EMA 20, EMA 50 и RSI 14 по завершённым свечам выбранного интервала.

Локальная история сохраняет до 300 изменений сигналов для каждого браузера. По LONG и SHORT сравниваются цены закрытия сигнальной свечи и свечи через час для того же контракта, биржи и интервала при следующем доступном сканировании. Равенство цен считается промахом. WAIT, старые записи без таймфрейма и прогнозы без итоговой свечи исключены из доли совпадений. Эта статистика оценивает направление, без комиссий и P&L.

## Дополнительная статистика счетов BingX

Для [Long Short Ratio History](https://github.com/BingX-API/api-ai-skills/blob/main/skills/swap-account/api-reference.md) нужны два [секрета Actions](https://github.com/Arkadiyepta/bybit-ai-bot-/settings/secrets/actions) с именами `BINGX_API_KEY` и `BINGX_API_SECRET`. Достаточно ключа BingX с правом чтения. После добавления можно открыть [BingX account ratios](https://github.com/Arkadiyepta/bybit-ai-bot-/actions/workflows/bingx-ratios.yml) и выбрать **Run workflow**. Публичные карточки работают без этого ключа.

Показывается последняя точка серии ACCOUNT за 12 часов с явным указанием BingX как площадки. Доля лонгов равна R / (1 + R), где R — отношение числа лонг-счетов к числу шорт-счетов. [BingX описывает агрегированную статистику топ-трейдеров](https://bingx.com/en/learn/article/what-is-bingx-liquidation-map-and-trading-data-how-to-use). При отсутствии отдельной выборки BingX появится пометка «Биржа не выделена».

## Strategy v2 — independent forward experiment

The completed 29 December 02:00–09:00 MSK journal stays in `hourly.json`; its
calls, trades and results are unchanged. Page v1.8 shows the new experiment
separately. No authenticated market endpoints or orders are used by v2.

- Fixed time cutoff: for target hour T, H1 features from closed candles up to
  T−1h only. Pre-record four plans before T; missing/late records are never
  reconstructed. The prospective window is 168 hours from the first scheduled
  full target hour (maximum 672 plans). Results after close use exact BingX
  H1, four 15m, twelve 5m and sixty 1m candles. Each 5m OHLC is checked directly.
- Trend from EMA20/50 and six-hour return; RSI/EMA agreement, opposing sweeps
  or breaks, and 24-hour relative volume >= 0.5. Alts with absolute 48-hour
  return correlation >= 0.35 must agree with the corresponding BTC trend.
  Synchronous Binance USDT-M last closed hour taker buy share and relative
  quote turnover provide a separate flow filter.
- Live gates: fresh CoinGlass overview (aggregate OI, weighted funding, 24h
  liquidation sides and futures volume), Binance one-hour OI change, latest
  BingX funding, and depth within ten basis points. Missing/stale mandatory
  inputs mean WAIT. 24h liquidations are context; they do not represent current
  position sizes or liquidation-map prices. Scheduled high-impact macro releases
  near the target and recent official risk headlines pause entry. World/political
  RSS headlines are displayed as context, not a directional news model. Some
  calendars/feeds may be incomplete.
- First three completed M5 candles only: a body in the direction of the plan
  must close beyond the high/low of the three preceding completed M5 bars.
  Enter on the following M1 open only if the level holds and price is within
  one pre-observed ATR of the reference. Stop 0.6 ATR, target 1.2 ATR, rounded
  contract ticks; minimum net reward/risk 1.5 and target net return 0.2%. Exit
  on TP/SL/end of hour. Unknown order within a minute is ambiguous. Fee 0.05%
  per side and assumed adverse slippage 0.02% per side, no funding or leverage.
  Observed OHLC is not proof of actual execution.
- Fixed historical test 2026-12-10 through 2026-12-20 UTC, before the prior
  21–29 December evaluation. 960 H1 observations, 57,600 matching minutes.
  Tests use price/volume and Binance flow only; no historic depth/CoinGlass/OI/
  funding/news data. 35 directional plans, 11 simulated entries, 5 positive,
  17/35 correct directions; +0.001876% per plan vs −0.070584% for the original
  ridge + limit plan on the same observations and cost assumptions. Only 11
  entries, so no established edge. See `tests/strategy-v2-history.json`.
- Reproduce: `python3 -B scripts/check_strategy_v2.py report.json`. All results
  derived from public APIs. The forward test reports WAIT, missing, ambiguous,
  scored directions and net returns separately. No parameters retuned against
  the historical test. The existing scheduled data workflow publishes the new
  journal using a compare-before-write guard and publication lead check. All
  readers can audit the first publication via GitHub commits.

## Strategy v3.1 — new prospective H1 test

The night journal and v2 journal remain separate and append-only. At deployment
the v2 first hour (11:00–12:00 MSK) was still open and its four plans were WAIT;
there was no completed live evidence to claim a v2 failure or success.

- v3.1 fixes its H1 prediction cutoff at T−45 minutes, using the first closed
  15m bar of the preceding hour plus 200 completed H1 bars, BTC correlation and
  partial move, and synchronous Binance H1 taker-volume features. Each score is
  trained on 432 previously resolved H1 labels. Direction is recorded even if
  trading filters refuse entry. A missing input is retried before the deadline;
  a started hour is never backfilled. Exact source data and late publication
  checks remain required.
- Before a simulated entry, the previous 96 retrospectively computed walk-forward predictions (each using only earlier resolved labels, not previously published live calls) must
  exceed both always-LONG and always-SHORT and reach >=55%. This is a conservative
  screening rule, not a significance claim. The tested directional score is
  not a calibrated probability. The unfiltered v3 position is recorded as a
  hypothetical comparison, independently of live depth, CoinGlass, funding,
  OI and macro gates.
- Fixed pre-hour breakout level, entry range, SL and TP. A completed M5
  directional body must break the level, and a later completed M5 must retest
  and close through it. The entry is simulated at M1 open one full minute
  after retest confirmation, subject to the published range, hold and net
  reward/risk >=1.5, estimated target net >=0.2%. Entry disallowed if SL is
  reached before confirmation. No wick-only entry. Minute covering TP+SL is
  ambiguous. Final OHLC independently reconciled H1/M15/M5/M1. Preliminary
  status may be updated on each data collection; only closed-hour verified
  results are final. Fee and slippage assumptions match v2.
- Historical comparison December 2–10 UTC, 768 observations and 46,080
  minutes: raw directional hits 379/768, always-LONG 372, always-SHORT 395.
  v2 mean +0.014917% per common plan (12 entries); unfiltered v3 −0.001639%
  (30 entries); v3.1 quality-filtered +0.001093% (4 entries). The quality
  filter was added after the initial v3 comparison, so the repeat is
  exploratory. Four entries cannot establish an edge; v2 outperformed v3.1
  on this sample. Live order book, funding, OI, CoinGlass and news were not
  reconstructed. See the separate report and reproducible script.
- The v3.1 paper experiment runs 29 December 2026, 12:00–18:00 MSK
  (six hours, at most 24 advance calls). The existing v2 comparator also
  stops at 18:00 MSK. The end was shortened before the first v3.1 hour;
  previously published plans and results remain unchanged. After the cutoff,
  the runners only settle existing plans. Direction accuracy,
  eligible plans, execution, missed hours, and cost-adjusted per-plan results
  are stored separately. GitHub schedules may be delayed; missed predictions
  remain missing. No order placement or credentials in v3.

### Independent forward-only 2R paper test (29 December, 13:00–18:00 MSK)

- Starting after the 12:00 hour has opened, so there is no retrospective
  enrollment. Uses original v3.1 forecasts, immutable source hashes and
  separately prepublished levels. Target is rounded outward to at least 2:1
  net reward/risk at the worst allowed entry, with 0.05% fee and 0.02% adverse
  slippage each side. Same closed M5 breakout/retest and one-minute delay.
- One 100 USDT research account divided into four 25 USDT sleeves, 10x,
  risk at most 1 USDT or 4% of sleeve equity (whichever is smaller), margin
  at most 80% of sleeve equity. Size determined at hypothetical entry;
  no fills before confirmation, no overlapping hourly positions per coin.
  An independently funded comparison account uses the raw directional
  forecast rather than the live eligibility gate, not a trading signal.
  Ambiguous or liquidation-uncertain outcomes block further entries in that
  sleeve; pending prior hours are settled first. Gaps can exceed stated risk.
- Excludes funding, order-size restrictions and actual mark-price liquidation.
  Notional and P&L are estimates, not real exchange-account operations.
