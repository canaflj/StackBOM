defmodule Core.MixProject do
  use Mix.Project

  def project, do: [app: :core, version: "0.1.0", deps: deps()]

  defp deps do
    [{:jason, "~> 1.2"}]
  end
end
