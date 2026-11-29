# Beli

[English](README.md) · **Español**

![Beli, el asistente violeta en 3D, con los logos de belo y 30X](docs/media/beli-cover-es.webp)

**Dale un plan a tu plata en un solo chat.** Cuéntale a Beli cuánto quieres ahorrar, qué factura se vence pronto o cuánto esperas gastar. Escríbele o envíale una nota de voz por WhatsApp o Telegram. Si el audio está habilitado, agrega **«Respóndeme en voz»** para escuchar un resumen en una voz colombiana.

Creado para el reto de banca agéntica de belo en el Hackathon 30X. [belo](https://www.belo.app/co) · [Hackathon 30X](https://hackathon.30x.com/)

[Mira la demo de Beli para la hackatón en YouTube (2:22)](https://youtube.com/shorts/OqWYzKN1Ehw)

## Qué puedes pedirle a Beli

Los GIFs recrean conversaciones del simulador con cuentas ficticias. Revisa las condiciones de cada movimiento antes de aprobarlo.

### 1. Dale un propósito a cada ingreso

**«Activa avisos de ingresos al 20%.»** Beli te avisa cuando llega un depósito, calcula cuánto puedes apartar y te ayuda a escoger una alcancía compatible. En el simulador puedes probar un movimiento a la alcancía con aprobación del titular.

**Próximamente.** Poner esa parte a generar rendimiento y recibir avisos cuando convenga moverla.

![Beli calcula qué parte de un depósito ficticio apartar y pregunta en qué alcancía guardarla](docs/media/beli-chat-income.gif)

### 2. Cobra y prepara tus próximos pagos

**«Crea un cobro de 19 USDT.»** Prueba a generar un enlace de cobro y consultar una cotización de cambio. Dile cuánto quieres reservar para impuestos y cuándo vencen el arriendo y las facturas. Beli guarda esas obligaciones cuando las confirmas. Para un cobro real, puede guiarte en belopay.

**Próximamente.** Reservar los impuestos y programar el pago de gastos fijos después de cobrar.

![Beli ayuda a un negocio ficticio a cobrar, revisar un cambio y planear una reserva para impuestos](docs/media/beli-chat-collections.gif)

### 3. Detecta los cobros que llaman la atención

**«¿Qué cobros raros tuve este mes?»** Beli identifica gastos inusuales y te ayuda a revisar las suscripciones y facturas que esperas. En el simulador puedes probar la congelación de una tarjeta con aprobación del titular.

**Próximamente.** Pagar facturas recurrentes al vencimiento y pausar automáticamente una tarjeta real cuando un cargo requiera revisión.

![Beli detecta un gasto inusual, lista las facturas guardadas y prepara una congelación simulada para revisión](docs/media/beli-chat-spending.gif)

### 4. Decide qué se paga

**«Prepara una cotización para pagar una factura de 12 USDT a Servicios Demo.»** Beli prepara el pago para que revises el monto y el destino antes de aprobarlo. Prueba el flujo con un comercio ficticio.

**Próximamente.** Definir un presupuesto de gastos y solicitar aprobación cuando una compra lo supere.

![Beli prepara el pago a un comercio ficticio y lo deja listo para que el titular lo revise](docs/media/beli-chat-budget.gif)

### 5. Anticípate a los gastos del próximo mes

**«¿Cuánto gastaremos el próximo mes?»** Beli sigue la tendencia de tus gastos recientes y resume todas las monedas en un pronóstico en dólares. Puedes pedir el pronóstico en una moneda específica.

![Beli pronostica el gasto del próximo mes en USD para una cuenta ficticia](docs/media/beli-chat-forecast.gif)

### 6. Encuentra las suscripciones que puedes dejar

**«¿Qué suscripciones puedo eliminar para ahorrar?»** Beli compara las suscripciones similares que guardaste y calcula cuánto podrías ahorrar en cada período de cobro. Cuéntale cuáles usas más para decidir con cuál quedarte.

![Beli compara dos suscripciones de streaming guardadas y muestra cuánto podrías ahorrar](docs/media/beli-chat-savings.gif)

### 7. Consulta cómo van tus ahorros frente al dólar

**«¿Qué rendimiento lleva mi alcancía? ¿Cómo cambió su moneda frente al dólar?»** Pregunta por la tasa o el rendimiento reportado por la alcancía cuando tu cuenta comparte esa información. En el panel puedes consultar cómo se movieron frente al USD las monedas con datos disponibles.

**Próximamente.** Ver el rendimiento de cada alcancía en dólares, incluidos los intereses y la variación de su moneda.

![Beli muestra un saldo de alcancía y explica cómo consultar la variación de una moneda frente al USD](docs/media/beli-chat-vaults.gif)

## Tu plata de un vistazo

Abre el panel para revisar tus movimientos, facturas recurrentes y gastos inusuales. Consulta también cómo se movieron tus monedas frente al dólar durante el último mes. [Vista móvil](docs/media/account-overview-mobile-es.webp)

![Resumen de la cuenta y sus gastos en el panel de Beli con datos ficticios](docs/media/account-overview-es.webp)

![Recorrido por el panel en español con movimientos, obligaciones, gastos inusuales y reglas guardadas](docs/media/account-dashboard-es.gif)

## Prueba Beli con dinero ficticio

El bot de staging incluye dos cuentas ficticias y un año de cargos de ejemplo de streaming, domicilios, telefonía y servicios del hogar. Prueba una conversación, revisa una cotización o envía **`/beli`** para ver a Beli en 3D. Las operaciones de una cuenta real dependen de los permisos que otorgue belo. [Presentación del producto en inglés](docs/submission.md) · [Casos de uso y arquitectura en inglés](docs/ARCHITECTURE.md#use-case-flows)

## Cómo empezar

Desde el directorio del proyecto en una Mac con Docker Compose, inicializa la configuración.

```sh
python3 scripts/environment.py production setup
python3 scripts/environment.py staging setup
```

1. Configura `HERMES_OPENAI_API_KEY` en el archivo privado `.env`. Agrega `OPENAI_TRANSCRIPTION_API_KEY` para recibir notas de voz. Ambos entornos usan esta configuración. Si usas el perfil de Colima del proyecto, selecciona Docker con `export DOCKER_CONTEXT=colima-banca`.
2. Configura `STAGING_TELEGRAM_BOT_TOKEN` en `.env.staging` con el token del bot dedicado. El nombre de usuario predeterminado es `BelocitoSTGBot`. Si usas otro bot de staging, configura también `STAGING_TELEGRAM_USERNAME`.
3. Ejecuta `python3 scripts/environment.py staging up`. Envía `/start` a [Beli en Telegram](https://t.me/BelocitoSTGBot), ejecuta `python3 scripts/environment.py staging link YOUR_TELEGRAM_ID` con el ID que recibas y envía la invitación en ese chat privado. Para ver la actividad, abre el [panel de staging en tu Mac](http://127.0.0.1:18080) e ingresa `STAGING_OWNER_SECRET` de `.env.staging` en **Clave de acceso del titular**.
4. Para recibir respuestas de audio, sigue la [configuración de voz](docs/whatsapp.md#enable-spoken-replies). Explora un año de cargos de ejemplo con `python3 -m scripts.recurring_demo history`.
5. Para tu cuenta real, configura las credenciales del canal de producción en `.env`, ejecuta `python3 scripts/environment.py production up` y autoriza el conector de la Mac. [Configuración de producción](docs/whatsapp.md) · [Vincular Telegram](docs/telegram.md) · [Autorizar belo](docs/belo-local.md) · [Panel del titular](http://127.0.0.1:8080) · [Arquitectura y escenarios de staging](docs/ARCHITECTURE.md)
