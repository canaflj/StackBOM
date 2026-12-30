defmodule Small.MixProject do
  use Mix.Project

  def deps do
    [
      {:plug, "1.14.0"},
      {:ecto_sql, "~> 3.10"},
      {:ex_doc, ">= 0.0.0", only: :dev, runtime: false},
      {:my_json, "== 1.4.0", hex: :jason},
      {:helper, path: "../helper"}
    ]
  end
end
