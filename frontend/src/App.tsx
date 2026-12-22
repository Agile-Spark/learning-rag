import { BrowserRouter, Route, Routes } from "react-router";

import AdminLayout from "./layouts/AdminLayout";
import TokenGate from "./lib/auth";
import { routes } from "./routes";

export default function App() {
  return (
    <TokenGate>
      <BrowserRouter>
        <Routes>
          <Route element={<AdminLayout />}>
            {routes.map((r) => (
              <Route key={r.path} path={r.path} element={r.element} />
            ))}
          </Route>
        </Routes>
      </BrowserRouter>
    </TokenGate>
  );
}
