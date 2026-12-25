// The only page anyone gets: Telegram's signature comes after the # of the
// address, which a browser never sends, so the first request can't have it.
// The rest (app.js, style.css) the Worker gives only to signed requests.
(() => {
  const data = window.Telegram?.WebApp?.initData, main = document.getElementById("app");
  const say = (text) => { main.textContent = text; };
  if (!data) return;
  const get = async (path) => {
    const r = await fetch(path, { headers: { Authorization: "tma " + data } });
    if (!r.ok) throw r.status;
    return r.text();
  };
  const open = async () => {
    say("");
    let css, js;
    try {
      [css, js] = await Promise.all([get("style.css"), get("app.js")]);
    } catch (e) {
      if (e === 401) return say("Закрой профиль и открой его ещё раз из бота.");
      say("Не получилось загрузить. Проверь связь. ");
      const again = document.createElement("button");
      again.textContent = "Повторить";
      again.onclick = open;
      return main.append(again);
    }
    document.head.append(Object.assign(document.createElement("style"), { textContent: css }));
    // In a function: Telegram for iOS declares globals of its own (var head, css,
    // style), and a const of the same name in app.js is a SyntaxError there.
    const url = URL.createObjectURL(new Blob(["(() => {\n", js, "\n})();"], { type: "text/javascript" }));
    document.body.append(Object.assign(document.createElement("script"), { src: url }));
  };
  open();
})();
