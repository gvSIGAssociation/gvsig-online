<sld:StyledLayerDescriptor xmlns:sld="http://www.opengis.net/sld" xmlns:ogc="http://www.opengis.net/ogc" xmlns:xlink="http://www.w3.org/1999/xlink" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" version="1.0.0">
  <sld:NamedLayer>
    <sld:Name>test_layer</sld:Name>
    <sld:UserStyle>
      <sld:Name>newsym_mark_rotation_field</sld:Name>
      <sld:Title>newsym_mark_rotation_field title</sld:Title>
      <sld:FeatureTypeStyle>
        <sld:Rule>
          <sld:Name>newsym_r</sld:Name>
          <sld:Title>newsym_r</sld:Title>
          <sld:PointSymbolizer>
            <sld:Graphic>
              <sld:Mark>
                <sld:WellKnownName>extshape://narrow</sld:WellKnownName>
                <sld:Fill>
                  <sld:CssParameter name="fill">#3366cc</sld:CssParameter>
                  <sld:CssParameter name="fill-opacity">0.8</sld:CssParameter>
                </sld:Fill>
                <sld:Stroke>
                  <sld:CssParameter name="stroke">#000000</sld:CssParameter>
                  <sld:CssParameter name="stroke-width">1</sld:CssParameter>
                  <sld:CssParameter name="stroke-opacity">1.0</sld:CssParameter>
                  <sld:CssParameter name="stroke-dasharray">2 1</sld:CssParameter>
                </sld:Stroke>
              </sld:Mark>
              <sld:Opacity>1</sld:Opacity>
              <sld:Size>12</sld:Size>
              <sld:Rotation>
                <ogc:Add>
                  <ogc:PropertyName>angulo</ogc:PropertyName>
                  <ogc:Literal>15</ogc:Literal>
                </ogc:Add>
              </sld:Rotation>
            </sld:Graphic>
            <sld:VendorOption name="gvsigol-symbol">{"columns":{"fill":"#3366cc","fill_opacity":0.8,"opacity":1,"rotation":15,"size":12,"stroke":"#000000","stroke_dash_array":"2 1","stroke_opacity":1.0,"stroke_width":1,"well_known_name":"circle"},"kind":"mark","options":{"displacement":{"x":0,"y":0},"fill":true,"rotation_field":"angulo","shape":"extshape://narrow","v":1},"parts":1,"v":1}</sld:VendorOption>
          </sld:PointSymbolizer>
        </sld:Rule>
      </sld:FeatureTypeStyle>
    </sld:UserStyle>
  </sld:NamedLayer>
</sld:StyledLayerDescriptor>
