// Never store CRM pages, API responses or attachments in a shared offline cache.
self.addEventListener("fetch", (event) => {
  if (event.request.mode === "navigate")
    event.respondWith(
      fetch(event.request).catch(
        () =>
          new Response(
            "<meta charset=utf-8><h2>CVIT CRM</h2>Немає зв’язку з сервером. Перевірте мережу й оновіть сторінку.",
            { headers: { "Content-Type": "text/html; charset=utf-8" } },
          ),
      ),
    );
});
