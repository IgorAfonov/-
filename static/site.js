const clientSelect = document.querySelector("#client-select");

if (clientSelect) {
  const newClientFields = document.querySelectorAll("[data-new-client]");
  const toggleFields = () => {
    const isNew = clientSelect.value === "new";
    for (const field of newClientFields) {
      field.hidden = !isNew;
      const input = field.querySelector("input");
      input.disabled = !isNew;
      input.required = isNew;
    }
  };
  clientSelect.addEventListener("change", toggleFields);
  toggleFields();
}

for (const form of document.querySelectorAll("[data-confirm]")) {
  form.addEventListener("submit", (event) => {
    if (!window.confirm(form.dataset.confirm)) event.preventDefault();
  });
}
